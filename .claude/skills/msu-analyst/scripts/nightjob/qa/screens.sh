#!/bin/sh
# Screenshot a whole nightjob report as readable tiles (the page is taller than one screenshot can hold).
#   screens.sh <report.html> <out-prefix> [dark]
# Writes <out-prefix>a00.png ... (sections up to Memory) and <out-prefix>b00.png ... (Disk I/O onwards).
set -e
H="$1"; P="$2"; D=$(dirname "$H"); T=$(dirname "$0")
python3 -I - "$H" "$D/_part2.html" <<'PY'
import sys
s = open(sys.argv[1]).read()
i = s.index('<section id="disk">'); j = s.index('<header>')
open(sys.argv[2], 'w').write(s[:j] + s[i:])
PY
"$T/shot.sh" "$H" "${P}_a.png" 1280 15500 "$3" >/dev/null; python3 -I "$T/tiles.py" "${P}_a.png" "${P}a" 1900
"$T/shot.sh" "$D/_part2.html" "${P}_b.png" 1280 15500 "$3" >/dev/null; python3 -I "$T/tiles.py" "${P}_b.png" "${P}b" 1900
rm -f "$D/_part2.html" "${P}_a.png" "${P}_b.png"
