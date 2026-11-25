"""Expand configs/matrix.yaml into one experiment config per mechanism x strategy, in configs/generated/.

    make matrix
"""
import argparse
import copy
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
BIDDER_CONFIGS = ROOT.parent / "Bidder-Simulation" / "configs"


def expand(matrix: dict) -> dict[str, dict]:
    configs = {}
    for mechanism, house in matrix["mechanisms"].items():
        for strategy, profiles in matrix["strategies"].items():
            name = f"{mechanism}--{strategy}"
            exp = {"name": name, **copy.deepcopy(matrix["base"])}
            exp["house"] = {**exp.get("house", {}), **house}
            exp["bidders"] = []
            for b in matrix["bidders"]:
                profile = profiles.get(b["name"], profiles["default"])
                config = f"configs/{profile}_{b['dataset']}.yaml"
                if not (BIDDER_CONFIGS.parent / config).exists():
                    raise SystemExit(f"{name}: no bidder config {config} in {BIDDER_CONFIGS.parent}")
                exp["bidders"].append({"name": b["name"], "config": config, "args": list(b.get("args", []))})
            configs[name] = exp
    return configs


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--matrix", type=Path, default=ROOT / "configs" / "matrix.yaml")
    ap.add_argument("--out", type=Path, default=ROOT / "configs" / "generated")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    for old in args.out.glob("*.yaml"):
        old.unlink()
    for name, exp in expand(yaml.safe_load(args.matrix.read_text())).items():
        path = args.out / f"{name}.yaml"
        path.write_text(f"# Generated from {args.matrix.name} by make_configs.py; edit the matrix, not this file.\n"
                        + yaml.safe_dump(exp, sort_keys=False))
        print(f"wrote {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
