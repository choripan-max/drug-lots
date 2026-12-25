"""Take the previous results apart again, so that new lots can be recognised."""
import gzip, json, sys
from pathlib import Path

out = Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=True)
for name, value in json.loads(gzip.decompress(Path(sys.argv[1]).read_bytes())).items():
    (out / Path(name).name).write_text(json.dumps(value, ensure_ascii=False), encoding="utf8")
