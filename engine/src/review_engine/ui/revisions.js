"use strict";

// Shared by the hosted Paper report and the manuscript dialog.
function revisionControls(root, id, token, render) {
  const url = "/api/runs/" + encodeURIComponent(id) + "/revisions";
  const controls = selector => [...root.querySelectorAll(selector)];
  let accepted = new Set(), answers = {}, busy = false, closed = false;

  function question(box, mode) {
    const id = box.dataset.question;
    const saved = answers[id];
    const applied = accepted.has(id);
    box.replaceChildren();
    function add(tag, text) {
      const el = document.createElement(tag);
      el.textContent = text;
      box.append(el);
      return el;
    }
    function action(text, choice) {
      const b = add("button", text);
      b.className = "btn";
      b.dataset.choice = choice;
      return b;
    }
    if (mode === "keep" || mode === "revise") {
      const revise = mode === "revise";
      const label = revise ? "Your proposed wording" : "Why keep this wording? Include a source if relevant.";
      add("strong", label);
      const input = add("textarea", "");
      input.setAttribute("aria-label", label);
      input.maxLength = 4000;
      input.rows = 5;
      input.value = saved?.choice === mode ? saved.text : revise ? box.dataset.original : "";
      action(revise ? "Preview change" : "Save reason", "save").dataset.mode = mode;
      action("Cancel", "cancel");
      input.focus();
      return;
    }
    if (saved?.choice === "revise") {
      add("strong", applied ? "Applied · your wording" : "Draft · not applied");
      add("del", box.dataset.original);
      add("ins", saved.text);
      if (box.dataset.format === "docx") {
        const b = action(applied ? "Undo" : "Apply to copy", "apply");
        b.dataset.edit = id;
        b.dataset.new = saved.text;
      } else add("p", "Use this wording in your editable source file.");
      if (applied) return;
    } else if (saved?.choice === "keep") {
      add("strong", "Original kept · author’s note");
      add("p", saved.text);
    } else add("strong", saved ? "Open · revisit later" : "Your decision");
    action("Keep original", "keep");
    action("Revise wording", "revise");
    action("Decide later", "later");
  }

  function paint() {
    if (closed) return;
    controls("[data-question]").forEach(box => question(box));
    controls("[data-edit]:not([data-choice])").forEach(b => {
      const done = accepted.has(b.dataset.edit);
      b.textContent = done ? "✓ Accepted · Undo" : "Accept change";
      b.hidden = !done && b.dataset.withdrawn === "true";
    });
    controls("[data-revised]").forEach(b => {
      b.textContent = "Open revised Word (" + accepted.size + ")";
      b.hidden = !accepted.size;
    });
    render(accepted, answers);
  }
  async function send(body) {
    if (busy) return;
    busy = true;
    try {
      const res = await fetch(url, {
        method: body ? "POST" : "GET",
        headers: {"X-Token": token, "Content-Type": "application/json"},
        body: JSON.stringify(body),
      });
      const result = await res.json();
      if (!res.ok) throw new Error(result.error);
      if (result.file) {
        const opened = await fetch("/api/open", {method:"POST", headers:{"X-Token":token, "Content-Type":"application/json"},
          body:JSON.stringify({path:result.file})});
        if (!opened.ok) throw new Error("Could not open the revised copy.");
      } else {
        accepted = new Set(result.accepted);
        answers = result.answers || {};
        paint();
      }
    } catch (e) {
      window.alert(e.message);
    } finally {
      busy = false;
    }
  }
  function click(e) {
    const button = e.target.closest("[data-edit], [data-revised], [data-choice]");
    if (!button || busy) return;
    const choice = button.dataset.choice;
    const box = button.closest("[data-question]");
    if (box && choice !== "apply") {
      if (choice === "save" || choice === "later") {
        send({action:"answer", id:box.dataset.question, choice:button.dataset.mode || "later",
          text:box.querySelector("textarea")?.value || ""});
      } else question(box, choice);
      return;
    }
    const id = button.dataset.edit;
    send(id ? {id, action:accepted.has(id) ? "undo" : "accept"} : {action:"export"});
  }
  root.addEventListener("click", click);
  const refresh = () => send();
  refresh();
  return {refresh, paint, close: () => { closed = true; root.removeEventListener("click", click); }};
}
