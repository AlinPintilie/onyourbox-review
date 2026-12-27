"""Look up changed terms in an optional local NLM MeSH index."""
import re
import sqlite3

from rapidfuzz.distance import DamerauLevenshtein


def _entry(db, term):
    if len(term) < 6 or not re.search(r"[a-zA-Z]", term):
        return None
    rows = db.execute("SELECT uid, heading, term FROM terms WHERE key=? LIMIT 8", (term.casefold(),)).fetchall()
    if not rows or len({r[0] for r in rows}) != 1:
        return None
    return next((r for r in rows if r[2] == r[1]), rows[0])


def _variants(before, after):
    """Expand from the changed words to phrases sharing up to five surrounding words."""
    old, new = before.split(), after.split()
    prefix = suffix = 0
    while prefix < min(len(old),len(new)) and old[prefix] == new[prefix]:
        prefix += 1
    while suffix < min(len(old),len(new))-prefix and old[-suffix-1] == new[-suffix-1]:
        suffix += 1
    for extra in range(5, -1, -1):
        for left in range(min(prefix, extra)+1):
            right = extra-left
            if right > suffix:
                continue
            a, b = prefix-left, suffix-right
            x, y = (" ".join(t[a:len(t)-b]).strip(" ,;:.") for t in (old,new))
            if x and y and x.casefold() != y.casefold():
                yield x, y


def check_term(db, before, after):
    if db is None:
        return
    for old, new in _variants(before, after):
        first, second = _entry(db, old), _entry(db, new)
        if not (first or second):
            continue
        uid, _, term = second or first
        year = db.execute("SELECT year FROM metadata").fetchone()[0]
        ev = dict(label=f"NLM MeSH {year} · {uid}", quote=term,
                  url=f"https://meshb.nlm.nih.gov/record/ui?ui={uid}")
        if first and second:
            reason = ("Both forms are indexed under the same heading. This does not require changing the wording."
                      if first[0] == second[0] else "The terms map to different headings. Check the intended meaning.")
        elif (second and len(new) >= 8 and re.fullmatch(r"[a-zA-Z ]+", old+new)
              and sorted(old.casefold()) == sorted(new.casefold())
              and DamerauLevenshtein.distance(old.casefold(), new.casefold()) == 1):
            return dict(status="verified", reason="The proposed spelling matches MeSH. Clinical meaning was not checked.", **ev)
        else:
            reason = ("MeSH lists the proposed term. Its suitability here is unconfirmed." if second else
                      "MeSH lists the original term. The replacement is unconfirmed.")
        return dict(status="unverified", reason=reason, **ev)


def open_mesh(library):
    root = getattr(library, "root", None)
    if root and (root / "mesh.sqlite3").is_file():
        return sqlite3.connect((root / "mesh.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)
