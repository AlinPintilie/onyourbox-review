"""Build the optional offline MeSH lookup from NLM descriptor XML on stdin."""
import argparse
import re
import sqlite3
import sys
import tempfile
from pathlib import Path
from xml.etree import ElementTree

from review_engine.config import default_home


def build(stream, db, year):
    db.execute("CREATE TABLE terms (key TEXT, uid TEXT, heading TEXT, term TEXT)")
    db.execute("CREATE TABLE metadata (year TEXT)")
    db.execute("INSERT INTO metadata VALUES (?)", (year,))
    count = 0
    for _, node in ElementTree.iterparse(stream):
        if node.tag != "DescriptorRecord":
            continue
        uid = node.findtext("DescriptorUI")
        heading = node.findtext("DescriptorName/String")
        if not heading or not re.fullmatch(r"D[0-9]+", uid or ""):
            raise ValueError("Invalid MeSH record")
        terms = {heading, *[t.text for t in node.findall("ConceptList/Concept/TermList/Term/String") if t.text]}
        db.executemany("INSERT INTO terms VALUES (?,?,?,?)", [(t.casefold(), uid, heading, t) for t in sorted(terms)])
        node.clear()
        count += 1
    if not count:
        raise ValueError("No MeSH descriptors found")
    db.execute("CREATE INDEX terms_key ON terms(key)")
    db.commit()
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument("--library", type=Path, default=default_home() / "library")
    args = parser.parse_args()
    args.library.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=args.library) as tmp:
        path = Path(tmp) / "mesh.sqlite3"
        db = sqlite3.connect(path)
        try:
            print(build(sys.stdin.buffer, db, args.year), "descriptors")
        finally:
            db.close()
        path.replace(args.library / path.name)
