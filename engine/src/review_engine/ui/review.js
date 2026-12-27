"use strict";

(() => {
  let revisions;
  const dialog = $("#review");
  const article = $("article", dialog);
  const list = $("nav", dialog);
  const filter = $("select", dialog);
  const detail = $("#review-detail");
  const prev = $("#review-prev");
  const next = $("#review-next");

  $("#review-close").onclick = () => dialog.close();
  dialog.addEventListener("close", () => {
    revisions?.close();
    revisions = null;
    $("#report").contentWindow?.dispatchEvent(new Event("refresh-revisions"));
    article.replaceChildren();
    list.replaceChildren();
    detail.replaceChildren();
    filter.onchange = prev.onclick = next.onclick = null;
  });

  $("#open-review").onclick = async () => {
    const run = cur();
    if (run?.status !== "done") return;
    try {
      const data = await api(`runs/${encodeURIComponent(run.id)}/manuscript`);
      if (cur()?.id !== run.id || dialog.open) return;
      render(data, base(run.summary.paper), run.id);
    } catch {
      if (cur()?.id === run.id) toast("Cannot load this manuscript. You can still use the report.", true);
    }
  };

  function add(parent, tag, text) {
    const el = document.createElement(tag);
    el.textContent = text;
    parent.append(el);
    return el;
  }

  function link(parent, text, url) {
    if (!url) return parent.append(text);
    const a = add(parent, "a", text + " ↗");
    a.href = url;
    a.rel = "noopener noreferrer";
    a.onclick = e => {
      e.preventDefault();
      api("open-url", {method:"POST", body:{url}}).catch(err => window.alert(err.message));
    };
  }

  function render({document: doc, findings, references, context, filters}, filename, runId) {
    $("#review-title").textContent = doc.title || filename;
    article.lang = doc.language || "en";
    const paragraphs = new Map();
    for (const p of doc.paragraphs) {
      const node = add(article, p.kind === "heading" ? "h2" : "p", p.text);
      paragraphs.set(p.id, { p, node, items: [] });
    }
    const refs = new Map(doc.references?.map(r => [r.index, r.paragraph_id]));
    const items = findings.map(f => {
      const target = paragraphs.get(f.location?.paragraph_id ?? refs.get(f.reference_index));
      const item = { f, target };
      target?.items.push(item);
      return item;
    });

    filter.replaceChildren(new Option(`All findings (${items.length})`, ""));
    const actionable = f => f.data?.question || f.data?.warning || f.data?.source_review;
    const questions = items.filter(i => actionable(i.f));
    const drafts = new Set(questions.filter(({f}) => f.data.source_review?.proposal || f.ai?.proposal));
    if (drafts.size) filter.add(new Option(`Suggested wording (${drafts.size})`, "drafts"));
    const matchesFilter = i => filter.value === "drafts" ? drafts.has(i) : !filter.value || i.f.filters.includes(filter.value);
    for (const [key, {label, count}] of Object.entries(filters)) {
      const option = new Option(`${label} (${count})`, key);
      option.disabled = !count;
      filter.add(option);
    }

    let visible, current;
    let accepted = new Set(), answers = {};
    let manual = {}, history = [], editor = null;
    const toggle = $("#edit-text"), log = $("#change-log"), modal = $("#edit-history");
    const aside = $("aside", dialog);
    const editable = doc.format === "docx";
    function mode(on) {
      article.classList.toggle("editing", on);
      toggle.setAttribute("aria-pressed", String(on));
      toggle.textContent = on ? "Select a paragraph · Exit" : "Edit text";
    }
    mode(false);
    aside.inert = false;
    toggle.hidden = log.hidden = !editable;
    toggle.disabled = log.disabled = true;
    toggle.onclick = () => mode(!article.classList.contains("editing"));
    $("#log-close").onclick = () => modal.close();
    const close = $("#review-close");
    close.disabled = false;
    dialog.oncancel = e => {
      if (editor) { e.preventDefault(); editor.input.focus(); }
    };
    function edit(target, version) {
      if (!editable || editor || !target?.node.hasAttribute("data-editable") || toggle.disabled) return;
      mode(false);
      const {p, node} = target;
      const before = node.textContent;
      node.replaceChildren();
      const input = add(node, "textarea", "");
      input.setAttribute("aria-label", "Edit paragraph");
      input.value = version ?? before;
      input.maxLength = 16000;
      editor = {target, input};
      const word = $("[data-revised]", dialog);
      close.disabled = toggle.disabled = log.disabled = word.disabled = aside.inert = true;
      function finish() {
        editor = null;
        close.disabled = toggle.disabled = log.disabled = word.disabled = aside.inert = false;
        draw(target);
      }
      function control(text, callback) {
        const b = add(node, "button", text);
        b.className = "btn";
        b.onclick = callback;
        return b;
      }
      async function save(action) {
        if (input.disabled) return;
        input.disabled = true;
        const ok = await revisions.send({action, pid:p.id, before, text:input.value});
        if (ok) finish();
        else { input.disabled = false; input.focus(); }
      }
      control("Save changes", () => save("edit")).classList.add("primary");
      control("Cancel", () => { if (!input.disabled) finish(); });
      if (manual[p.id]) control("Reset paragraph", () => save("reset"));
      input.onkeydown = e => {
        if (e.key === "Enter") {
          e.preventDefault();
          if (e.metaKey || e.ctrlKey) save("edit");
        }
      };
      input.style.height = Math.min(input.scrollHeight + 10, article.clientHeight * 0.7) + "px";
      input.focus({preventScroll:true});
      node.scrollIntoView({block:"center"});
    }
    for (const target of paragraphs.values()) {
      if (!editable || !/^p\d+$/.test(target.p.id)) continue;
      const node = target.node;
      node.dataset.editable = "";
      node.title = "Double-click to edit this paragraph";
      node.addEventListener("dblclick", () => edit(target));
      node.addEventListener("click", e => {
        if (editor?.target === target) return;
        if (editor || article.classList.contains("editing")) {
          e.stopImmediatePropagation();
          if (!editor) edit(target);
        }
      }, true);
    }
    log.onclick = () => {
      const entries = $("#change-entries");
      entries.replaceChildren();
      if (!history.length) add(entries, "p", "No text changes recorded yet.");
      const labels = {accept:"Suggestion accepted", approve:"Wording approved", undo:"Change undone",
        reset:"Paragraph reset", edit:"Paragraph edited"};
      for (const entry of [...history].reverse()) {
        const target = paragraphs.get(entry.pid);
        const row = add(entries, "section", "");
        add(row, "strong", labels[entry.action] || "Text changed");
        add(row, "div", [target?.p.section, new Date(entry.time * 1000).toLocaleString()].filter(Boolean).join(" · "));
        add(row, "del", entry.before);
        add(row, "ins", entry.after);
        if (target?.node.hasAttribute("data-editable")) {
          const restore = add(row, "button", "Preview previous version");
          restore.className = "btn";
          restore.onclick = () => { modal.close(); edit(target, entry.before); };
        }
      }
      modal.showModal();
    };
    function draw(target, selected = current) {
      if (editor?.target === target) return;
      target.node.classList.toggle("manual", !!manual[target.p.id]);
      if (manual[target.p.id]) {
        target.node.textContent = manual[target.p.id];
        return;
      }
      const {p, node, items} = target;
      const chars = Array.from(p.text);
      const edits = items.filter(i => accepted.has(i.f.id));
      const active = selected?.target === target ? selected.f.location : null;
      if (active && !edits.includes(selected) && !edits.some(i =>
          i.f.location.start < active.end && active.start < i.f.location.end)) edits.push(selected);
      node.replaceChildren();
      let pos = 0;
      for (const {f} of edits.sort((a,b) => a.f.location.start - b.f.location.start)) {
        const {start, end, text} = f.location;
        if (!text || start < pos || end > chars.length || chars.slice(start,end).join("") !== text) continue;
        node.append(chars.slice(pos,start).join(""));
        const done = accepted.has(f.id);
        const mark = add(node, "mark", done ? (answers[f.id]?.text || f.data.replacement) : text);
        mark.classList.toggle("applied", done);
        mark.classList.toggle("active", f.location === active);
        pos = end;
      }
      node.append(chars.slice(pos).join(""));
    }

    function select(item) {
      if (editor) return;
      if (current?.target) {
        const previous = current.target;
        draw(previous, null);
        previous.node.classList.remove("selected");
      }
      current?.button.removeAttribute("aria-current");
      current = item;
      const index = visible.indexOf(item);
      prev.disabled = index <= 0;
      next.disabled = index >= visible.length - 1;
      detail.replaceChildren();
      if (!item) {
        detail.textContent = "No findings for this manuscript.";
        return;
      }
      const { f, target, button } = item;
      button.setAttribute("aria-current", "true");
      list.scrollTop = button.offsetTop - list.clientHeight / 2;
      const page = target?.p.page;
      const where = target ? [target.p.section, page && `Page ${page}`].filter(Boolean).join(" · ") || "Manuscript"
        : "No linked passage";
      const group = f.filters[0];
      const meta = add(detail, "small", `${index + 1} of ${visible.length} · `);
      const badge = add(meta, "strong", filters[group].label);
      badge.className = "group-" + group;
      meta.append(" · " + where);
      add(detail, "h2", f.title);
      const source = f.data?.source_review;
      const proposal = source?.proposal || f.ai?.proposal || "";
      if (source) {
        add(detail, "p", f.message);
        link(detail, source.label, source.url);
      }
      if (actionable(f)) {
        const controls = add(detail, "div", "");
        Object.assign(controls.dataset, {question:f.id, original:f.location.text,
          format:doc.format, proposal, clarification:source ? "yes" : ""});
        revisions?.paint();
      } else add(detail, "p", f.message);
      if (f.suggestion && !proposal && !f.data?.warning) {
        add(detail, "strong", "Suggestion");
        add(detail, "p", f.suggestion);
      }
      if (f.data?.question || f.data?.warning) {
        const ref = references.find(r => r.index === f.reference_index);
        const box = add(detail, "details", "");
        box.className = "basis";
        box.open = !!f.data.warning;
        const label = f.evidence?.[0]?.label || "";
        add(box, "summary", label ? "Check evidence · " + label : "Why this question?");
        if (f.evidence?.length) {
          add(box, "strong", f.ai?.evidence_verified ? "Source passage" : "Related passage · context only");
          for (const e of f.evidence) {
            add(box, "blockquote", e.text);
            add(box, "div", e.label + (e.page ? " · p. " + e.page : ""));
          }
        }
        if (ref?.doi) link(box, ref.doi, "https://doi.org/" + ref.doi);
        add(box, "p", "AI assessment · " + f.message);
      }
      if (f.kind === "editorial" && f.data.display !== "previous") {
        const check = f.data.verification;
        const style = f.data.display === "style";
        const box = add(detail, style ? "details" : "div", "");
        box.className = "basis " + f.data.display;
        add(box, style ? "summary" : "strong", style ? "Why is this optional?" : "Verified");
        if (!style) box.append(" · " + check.reason);
        for (const item of check.alternatives || [check]) {
          if (!item.label) continue;
          const line = add(box, "p", "");
          link(line, item.label, item.url);
          if (item.page) line.append(" · p. " + item.page);
          if (item.page && item.sha) {
            line.append(" ");
            link(line, "PDF", location.origin + "/library/" + item.sha + ".pdf?token=" +
              encodeURIComponent(token) + "#page=" + item.page);
          }
          if (item.summary) add(box, "p", item.summary);
          if (item.quote) add(box, "blockquote", item.quote);
        }
        const refs = context[f.location?.paragraph_id];
        if (!style && refs?.length) {
          const more = add(box, "details", "");
          add(more, "summary", "Paragraph references · context only");
          for (const ref of refs) link(add(more, "p", ref.label + " "), ref.title, ref.link);
        }
      }
      if (doc.format === "docx" && f.kind === "editorial" && f.location && f.data?.replacement) {
        const button = add(detail, "button", "Accept change");
        button.className = "btn primary";
        button.dataset.edit = f.id;
        button.dataset.withdrawn = String(f.data.display === "previous");
        button.hidden = true;
        revisions?.paint();
      }
      detail.scrollTop = 0;
      if (target) {
        target.node.classList.add("selected");
        draw(target);
        ($("mark.active", target.node) || target.node).scrollIntoView({ block: "center" });
      }
    }

    function itemLabel(f) {
      if (!actionable(f)) return f.title;
      const state = accepted.has(f.id) ? "Applied" :
        ({keep:"Kept", revise:"Draft", later:"Later"})[answers[f.id]?.choice] || "Open";
      const text = f.location.text;
      return state + " · " + text.slice(0, 76) + (text.length > 76 ? "…" : "");
    }

    function refresh() {
      visible = items.filter(matchesFilter);
      list.replaceChildren();
      for (const item of visible) {
        item.button = add(list, "button", itemLabel(item.f));
        item.button.dataset.finding = item.f.id;
        item.button.onclick = () => select(item);
      }
      for (const { node, items } of paragraphs.values()) {
        const matches = items.filter(matchesFilter);
        node.classList.toggle("linked", matches.length > 0);
        node.onclick = matches.length ? e => { if (!e.target.closest("button, textarea")) select(matches[(matches.indexOf(current) + 1) % matches.length]); } : null;
      }
      select(visible[0]);
    }

    filter.onchange = refresh;
    prev.onclick = () => select(visible[visible.indexOf(current) - 1]);
    next.onclick = () => select(visible[visible.indexOf(current) + 1]);
    $("[data-revised]", dialog).hidden = true;
    if (editable || findings.some(f => f.kind === "editorial" || actionable(f))) {
      revisions = revisionControls(dialog, runId, token, (ids, saved, edits, entries) => {
        manual = edits;
        history = entries;
        log.textContent = "Change log (" + entries.length + ")";
        if (!editor) toggle.disabled = log.disabled = false;
        answers = saved;
        if (accepted === ids) return;
        accepted = ids;
        for (const item of questions) if (item.button) item.button.textContent = itemLabel(item.f);
        for (const target of paragraphs.values()) draw(target);
      });
    }
    dialog.showModal();
    article.scrollTop = 0;
    refresh();
  }
})();
