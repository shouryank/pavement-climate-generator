"""Generate the protected Historical HCD library for the three special models.

The job is resumable: an existing station/model output is skipped.
"""

import argparse
import contextlib
from pathlib import Path

from generator_frontend import run_one_generation


MODELS = ("GFDL-CM3", "HadGEM2-CC", "MRI-CGCM3")
SCENARIO = "historical"
START_YEAR = 1950
END_YEAR = 2005


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario-root", type=Path, required=True)
    parser.add_argument("--source-hcd-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--log", type=Path, default=Path("historical_preload_generation.log"))
    parser.add_argument("--models", nargs="+", choices=MODELS, default=list(MODELS))
    args = parser.parse_args()

    sources = sorted(args.source_hcd_root.glob("*.hcd"))
    if not sources:
        raise SystemExit(f"No source HCD files found in {args.source_hcd_root}")

    total = len(sources) * len(args.models)
    succeeded = failed = 0
    args.log.parent.mkdir(parents=True, exist_ok=True)

    with args.log.open("a", encoding="utf-8") as log:
        log.write(f"Starting Historical preload: {len(sources)} stations, {len(args.models)} models\n")
        for model in args.models:
            model_base = args.scenario_root / SCENARIO / model
            if not model_base.is_dir():
                raise SystemExit(f"Missing historical model folder: {model_base}")

            for source in sources:
                try:
                    # The calculation engine is verbose; retain its diagnostics in
                    # the run log instead of flooding the terminal.
                    with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                        output = run_one_generation(
                            city="(preload)",
                            info=None,
                            scenario=SCENARIO,
                            model=model,
                            scenario_root=args.scenario_root,
                            output_base=args.output_root,
                            start_year=START_YEAR,
                            end_year=END_YEAR,
                            overwrite=False,
                            hcd_in_override=source,
                        )
                    succeeded += 1
                    print(f"[{succeeded + failed}/{total}] OK {model}/{source.name} -> {output}", flush=True)
                except Exception as exc:
                    failed += 1
                    message = f"[{succeeded + failed}/{total}] FAIL {model}/{source.name}: {exc}"
                    print(message, flush=True)
                    log.write(message + "\n")
                    log.flush()

        summary = f"Complete: successful/skipped={succeeded}, failed={failed}, total={total}"
        print(summary, flush=True)
        log.write(summary + "\n")

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
