"""Prepare/compile/package only SAM 3.1 Quality; no alternate precision models."""
import argparse
import json
from pathlib import Path
import sys
sys.dont_write_bytecode = True
from app.bundle import inspect, pack

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["verify","prepare","pack"], nargs="?", default="verify")
    parser.add_argument("--source", type=Path, default=ROOT/"export-work")
    args = parser.parse_args()
    bundle = ROOT/"SAM 3.1 Quality.nb"
    if args.action=="prepare":
        from exporter.prepare import prepare
        prepare(args.source)
        return
    if args.action=="pack":
        pack(args.source,bundle,ROOT/"sam3.1_multiplex.pt")
    manifest = inspect(bundle)
    print(json.dumps({"bundle":str(bundle),"format":manifest["format"],"stages":manifest["stages"],
                      "verified_members":len(manifest["files"]),"bytes":bundle.stat().st_size},indent=2))


if __name__=="__main__":
    main()
