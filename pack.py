"""Put all result files into one small file for the website."""
import gzip, json, sys
from pathlib import Path

data = {f.name: json.loads(f.read_text(encoding="utf8")) for f in sorted(Path("site/data").glob("*.json"))}
assert len(data) == 16 and len(data["index.json"]) == 15, "results are incomplete"
out = Path(sys.argv[1])
out.parent.mkdir(parents=True, exist_ok=True)
out.write_bytes(gzip.compress(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode(), 9, mtime=0))
