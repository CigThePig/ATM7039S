"""Expand the checked-in atlas at build time. Never parse card artwork."""
from pathlib import Path
import gzip
import hashlib

data = gzip.decompress(Path(__file__).with_name("atlas.gz").read_bytes())
if hashlib.sha256(data).hexdigest() != "b3027e3ee78c76833c65c6a75f525156ef05296a72668ae1f7a59bca91b6f271":
    raise SystemExit("wrong OpenOyster atlas")
print("static const unsigned char atlas[] = {")
for i in range(0,len(data),32):
    print(",".join(map(str,data[i:i+32]))+",")
print("};")
