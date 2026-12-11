#!/usr/bin/env python3
"""Turn the Daily Agenda PowerPoint into dashboard plan documents.

Reads each agenda slide (title like "Friday 12/11/26 Today's Agenda:", a
class label "Biology" or "AP Bio", the agenda bullets, a "Reminder:" box and
callout shapes such as "6 Days Left!"), compares the result with the plans
already stored, and writes one JSON file per plan that changed plus a
manifest for db_write_files.

Usage:
  import_agenda.py DECK.pptx EXISTING.txt OUT_DIR [--today YYYY-MM-DD] [--back 7] [--ahead 60]

EXISTING.txt is a db_list as_file dump of the "plans" collection (one JSON
object per line with id, data, version). OUT_DIR receives the plan files
manifest.json and ops.json (ready for db_write). A plan is rewritten only when its slide changed since the
last import, so check-offs made on the board survive.
"""
import argparse, datetime, hashlib, json, os, re, sys
from zoneinfo import ZoneInfo
from pptx import Presentation

DATE_RE = re.compile(r"(?:mon|tues|wednes|thurs|fri|satur|sun)day\s+(\d{1,2})/(\d{1,2})/(\d{2,4})", re.I)
CLASS_LABELS = {"ap bio": "ap", "ap biology": "ap", "biology": "bio", "bio": "bio"}
CALLOUT = re.compile(r"explosion|speech|callout|star|cloud|banner|wave|bubble", re.I)
MOVE_TO_REMINDERS = re.compile(r"^(reminder|homework)\b", re.I)


def clean(t):
    t = t.replace("", "→").replace("\u000b", " ")
    t = "".join(ch for ch in t if not (0xE000 <= ord(ch) <= 0xF8FF))
    return re.sub(r"\s+", " ", t).strip()


def shape_lines(sh):
    return [(p.level, clean(p.text)) for p in sh.text_frame.paragraphs if clean(p.text)]


def parse_slide(slide):
    date, classes, body, reminders = None, set(), None, []
    shapes = [s for s in slide.shapes if s.has_text_frame and clean(s.text_frame.text)]
    for sh in shapes:
        text = clean(sh.text_frame.text)
        m = DATE_RE.search(text)
        if m and date is None and "agenda" in text.lower():
            mo, d, y = (int(x) for x in m.groups())
            y = y + 2000 if y < 100 else y
            try:
                date = datetime.date(y, mo, d).isoformat()
            except ValueError:
                return None
            continue
        if text.lower() in CLASS_LABELS:
            classes.add(CLASS_LABELS[text.lower()])
            continue
        if text.lower().startswith("this photo by"):
            continue
        if sh.is_placeholder and body is None and str(sh.placeholder_format.type).split(".")[-1].split(" ")[0] not in ("TITLE", "CENTER_TITLE"):
            body = sh
            continue
        lines = shape_lines(sh)
        if lines and lines[0][1].lower().startswith("reminder"):
            first = re.sub(r"^reminders?\s*:?\s*", "", lines[0][1], flags=re.I)
            reminders += ([first] if first else []) + [t for _, t in lines[1:]]
        elif CALLOUT.search(sh.name):
            reminders.append(" ".join(t for _, t in lines))
    if not date or body is None:
        return None
    agenda, moved = [], False
    for level, t in shape_lines(body):
        if level == 0:
            moved = bool(MOVE_TO_REMINDERS.match(t))
            if moved:
                r = re.sub(r"^reminders?\s*:\s*", "", t, flags=re.I)
                reminders.append(r)
            else:
                agenda.append(t)
        elif moved:
            reminders.append(t)
        elif agenda:
            agenda.append("- " + t)
    return {"date": date, "classes": sorted(classes) or ["ap", "bio"],
            "agenda": "\n".join(agenda), "hw": "\n".join(dict.fromkeys(r for r in reminders if r))}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("deck"); ap.add_argument("existing"); ap.add_argument("out")
    ap.add_argument("--today"); ap.add_argument("--back", type=int, default=7); ap.add_argument("--ahead", type=int, default=60)
    a = ap.parse_args()
    today = datetime.date.fromisoformat(a.today) if a.today else datetime.datetime.now(ZoneInfo("America/Detroit")).date()
    lo, hi = (today - datetime.timedelta(days=a.back)).isoformat(), (today + datetime.timedelta(days=a.ahead)).isoformat()

    plans = {}
    for slide in Presentation(a.deck).slides:
        if slide._element.get("show") == "0":
            continue
        p = parse_slide(slide)
        if p and lo <= p["date"] <= hi:
            for c in p["classes"]:
                plans[f"{c}_{p['date']}"] = (c, p)  # later slides win

    existing = {}
    if os.path.exists(a.existing):
        for line in open(a.existing, encoding="utf-8"):
            line = line.strip()
            if line.startswith("{"):
                o = json.loads(line)
                existing[o.get("id")] = o

    os.makedirs(a.out, exist_ok=True)
    manifest, report = [], []
    for doc_id, (c, p) in sorted(plans.items()):
        sig = hashlib.sha1(json.dumps([p["agenda"], p["hw"]]).encode()).hexdigest()[:16]
        old = existing.get(doc_id) or {}
        od = old.get("data") or {}
        if od.get("sig") == sig:
            continue
        keep = od if od.get("src") == "pptx" else {}
        doc = {"c": c, "date": p["date"], "agenda": p["agenda"], "hw": p["hw"], "target": "",
               "doNow": keep.get("doNow", ""), "evName": keep.get("evName", ""), "evDate": keep.get("evDate", ""),
               "word": keep.get("word", ""), "safe": keep.get("safe", ""),
               "done": keep.get("done", []) if keep.get("agenda") == p["agenda"] else [],
               "src": "pptx", "sig": sig}
        fp = os.path.abspath(os.path.join(a.out, doc_id + ".json"))
        json.dump(doc, open(fp, "w", encoding="utf-8"), ensure_ascii=False)
        entry = {"op": "set", "path": "plans/" + doc_id, "file_path": fp}
        if old.get("version"):
            entry["ifVersion"] = old["version"]
        manifest.append(entry)
        report.append(f"{doc_id}: {len(p['agenda'].splitlines())} agenda lines, {len(p['hw'].splitlines()) if p['hw'] else 0} reminders")
    json.dump(manifest, open(os.path.join(a.out, "manifest.json"), "w"), indent=1)
    ops = []
    for e in manifest:
        o = {"op": "set", "path": e["path"], "data": json.load(open(e["file_path"], encoding="utf-8"))}
        if "ifVersion" in e:
            o["ifVersion"] = e["ifVersion"]
        ops.append(o)
    json.dump(ops, open(os.path.join(a.out, "ops.json"), "w", encoding="utf-8"), ensure_ascii=False)
    print(f"today={today} window={lo}..{hi} slides_in_window={len(plans)} to_write={len(manifest)}")
    print("\n".join(report))


if __name__ == "__main__":
    sys.exit(main())
