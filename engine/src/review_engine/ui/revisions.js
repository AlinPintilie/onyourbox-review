"use strict";

// Shared by the hosted Paper report and the manuscript dialog.
function revisionControls(root, id, token, render) {
  const url = "/api/runs/" + encodeURIComponent(id) + "/revisions";
  const controls = selector => [...root.querySelectorAll(selector)];
  let accepted = new Set(), answers = {}, manual = {}, history = [], busy = false, closed = false;

  function question(box, mode) {
    const id = box.dataset.question;
    const saved = answers[id];
    const draft = box.dataset.proposal;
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
      const label = revise ? "Your proposed wording" : "Reason or source (optional)";
      add("strong", label);
      const input = add("textarea", "");
      input.setAttribute("aria-label", label);
      input.maxLength = 4000;
      input.rows = 5;
      input.value = saved?.choice === mode ? saved.text : revise ? (draft || box.dataset.original) : "";
      action(revise ? "Preview change" : "Save reason", "save").dataset.mode = mode;
      action("Cancel", "cancel");
      input.focus();
      return;
    }
    if (draft && !applied && (!saved || saved.choice === "later")) {
      add("strong", box.dataset.clarification ? "Optional wording" : "AI draft · check against the source");
      add("ins", draft);
      if (box.dataset.format === "docx") action("Approve change", "approve");
      action("Edit suggestion", "revise");
      action("Keep original", "keep");
      action("Decide later", "later");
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
      add("strong", "Original kept");
      if (saved.text) add("p", saved.text);
      action(saved.text ? "Edit reason" : "Add reason (optional)", "note");
    } else add("strong", saved ? "Open · revisit later" : "Your decision");
    if (saved?.choice !== "keep") action("Keep original", "keep");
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
      const count = accepted.size + Object.keys(manual).length;
      b.textContent = "Open revised Word (" + count + ")";
      b.hidden = !count;
    });
    render(accepted, answers, manual, history);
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
        manual = result.manual || {};
        history = result.history || [];
        paint();
      }
      return true;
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
      if (choice === "approve") {
        send({action:"approve", id:box.dataset.question, text:box.dataset.proposal});
      } else if (choice === "keep") {
        send({action:"answer", id:box.dataset.question, choice:"keep"});
      } else if (choice === "note") {
        question(box, "keep");
      } else if (choice === "save" || choice === "later") {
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
  return {refresh, paint, send, close: () => { closed = true; root.removeEventListener("click", click); }};
}
