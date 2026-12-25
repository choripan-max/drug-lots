# Drug lots without offers

Scans the EU tender database TED for drug lots that got no offers, several times every working day.
The newest results are in the branch `results`, in the file `latest.json.gz`. The website loads them from there.

`update.py` runs the scan, `scanner.py` reads the notices, `translate.py` finds the English names.
