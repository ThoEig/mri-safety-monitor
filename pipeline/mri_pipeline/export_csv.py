"""Export incidents to CSV (all datapoints with their *_source columns).
  python -m mri_pipeline.export_csv data/mri_full.sqlite out.csv [--all]"""
import csv, sqlite3, sys

src, dst = sys.argv[1], sys.argv[2]
where = "" if "--all" in sys.argv else "WHERE mri_incident != 'No (keyword filter)'"
con = sqlite3.connect(src)
cur = con.execute(f"SELECT * FROM incidents {where} ORDER BY date_reported")
with open(dst, "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow([c[0] for c in cur.description])
    n = 0
    for r in cur:
        w.writerow(r); n += 1
print(f"{dst}: {n} rows")
