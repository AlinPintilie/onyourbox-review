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
    const questions = items.filter(i => i.f.filters.includes("questions"));
    const matchesFilter = i => !filter.value || i.f.filters.includes(filter.value);
    for (const [key, {label, count}] of Object.entries(filters)) {
      const option = new Option(`${label} (${count})`, key);
      option.disabled = !count;
      filter.add(option);
    }

    let visible, current;
    let accepted = new Set(), answers = {};
    function draw(target, selected = current) {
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
      if (!f.data?.question) add(detail, "p", f.message);
      if (f.suggestion) {
        add(detail, "strong", "Suggestion");
        add(detail, "p", f.suggestion);
      }
      if (f.data?.question || f.data?.warning) {
        const ref = references.find(r => r.index === f.reference_index);
        const box = add(detail, f.data.question ? "details" : "div", "");
        box.className = "basis";
        if (f.data.question) {
          const label = f.evidence?.[0]?.label || "";
          add(box, "summary", label ? "Check evidence · " + label : "Why this question?");
          add(box, "p", "AI assessment · " + f.message);
        }
        if (f.evidence?.length) {
          add(box, "strong", f.ai?.evidence_verified ? "Source passage" : "Related passage · context only");
          for (const e of f.evidence) {
            add(box, "blockquote", e.text);
            add(box, "div", e.label + (e.page ? " · p. " + e.page : ""));
          }
        }
        if (ref?.doi) link(box, ref.doi, "https://doi.org/" + ref.doi);
        if (f.data.question) {
          const question = add(detail, "div", "");
          Object.assign(question.dataset, {question:f.id, original:f.location.text, format:doc.format});
          revisions?.paint();
        }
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
      if (!f.data?.question) return f.title;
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
        node.onclick = matches.length ? () => select(matches[(matches.indexOf(current) + 1) % matches.length]) : null;
      }
      select(visible[0]);
    }

    filter.onchange = refresh;
    prev.onclick = () => select(visible[visible.indexOf(current) - 1]);
    next.onclick = () => select(visible[visible.indexOf(current) + 1]);
    $("[data-revised]", dialog).hidden = true;
    if (findings.some(f => f.kind === "editorial" || f.data?.question)) {
      revisions = revisionControls(dialog, runId, token, (ids, saved) => {
        answers = saved;
        if (accepted === ids) return;
        accepted = ids;
        for (const item of questions) if (item.button) item.button.textContent = itemLabel(item.f);
        for (const target of paragraphs.values()) if (target.items.length) draw(target);
      });
    }
    dialog.showModal();
    article.scrollTop = 0;
    refresh();
  }
})();
