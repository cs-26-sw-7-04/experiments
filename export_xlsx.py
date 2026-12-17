"""Write every run in results/ to an Excel workbook, with paired, seed-by-seed comparisons between configurations.

    make xlsx                          # results/welfare_comparison.xlsx (created, or refreshed in place)
    make xlsx XLSX_ARGS=--fresh        # rebuild from scratch, dropping any edits made in the workbook

Sheets:
  Runs       one row per results/<config>/seed-<n>/metrics.json, every numeric metric flattened to a dotted
             column name (as aggregate.py does). Pure data, rewritten on every export.
  Summary    one row per config (mechanism x strategy), one column per measure: the average over every seed in
             Runs of (run / reference config's run on the same seed - 1). More seeds just enlarge the sample.
  Paired     the per-run changes Summary averages; rebuilt on every export.
  Settings   the baseline config, the reference strategy and mechanism, and the seeds to compare (inputs).
  <compare>  one sheet per metric: per config, the mean and the average over seeds of (run / reference run on
             the same seed - 1), against three references; then mechanism x strategy matrices of the same numbers.
             The metric cell at the top can be changed to any column name in Runs.

Refreshing an existing workbook rewrites Runs and Paired only, creates Summary if it is missing, and adds configs,
mechanisms and strategies it has not seen to the first free slots of Summary and each comparison sheet, so the
formulas, settings and anything else edited by hand stay.
"""
import argparse
import json
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.formatting.rule import ColorScaleRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter as col
from openpyxl.worksheet.datavalidation import DataValidation

ROOT = Path(__file__).resolve().parent

# Layout. Changing these needs --fresh, since an existing workbook keeps the old positions.
MAX_RUN_ROW = 10000          # formulas read Runs!A2:..10000
MAX_RUN_COL = "ZZ"           # and up to column ZZ (702 columns)
SEED_SLOTS = 10              # per-seed columns in each comparison block
CONFIG_SLOTS = 60            # config rows in each comparison sheet (filled, then free for new configs)
MECH_SLOTS = 10              # rows of each matrix
STRAT_SLOTS = 10             # columns of each matrix
FIRST = 13                   # first config row in a comparison sheet
LAST = FIRST + CONFIG_SLOTS - 1

COMPARE_SHEETS = [           # (sheet name, default metric)
    ("Realised welfare", "welfare.realised"),
    ("Achieved welfare", "welfare.achieved"),
    ("Custom metric", "welfare.efficiency_realised"),
]
DEFAULTS = {"baseline": "vcg-comb--truthful", "strategy": "truthful", "mechanism": "vcg-comb"}

FONT = "Arial"
BOLD = Font(name=FONT, bold=True)
TITLE = Font(name=FONT, bold=True, size=14)
NOTE = Font(name=FONT, italic=True, color="666666")
BLUE = Font(name=FONT, color="0000FF")
GREEN = Font(name=FONT, color="008000")
PLAIN = Font(name=FONT)
INPUT = PatternFill("solid", fgColor="FFFF00")
HEAD = PatternFill("solid", fgColor="D9E1F2")
BLOCK = PatternFill("solid", fgColor="EDEDED")
THIN = Border(bottom=Side(style="thin", color="999999"))
PCT = "0.0%;-0.0%;0.0%"
NUM = "#,##0.00"

CFG = f"Runs!$A$2:$A${MAX_RUN_ROW}"
SEED = f"Runs!$B$2:$B${MAX_RUN_ROW}"
METRIC = f"INDEX(Runs!$A$2:${MAX_RUN_COL}${MAX_RUN_ROW},0,$B$6)"   # the column picked by the sheet's metric cell


def flatten(metrics: dict, prefix: str = "") -> dict:
    """Numeric leaves under dotted names, in file order. Booleans and strings are left out."""
    flat = {}
    for key, value in metrics.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(flatten(value, name + "."))
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            flat[name] = value
    return flat


def load_runs(results: Path) -> list[dict]:
    runs = []
    for path in sorted(results.glob("*/seed-*/metrics.json")):
        config, seed = path.parent.parent.name, int(path.parent.name.removeprefix("seed-"))
        metrics = json.loads(path.read_text())
        mechanism, _, strategy = config.partition("--")
        runs.append({"config": config, "seed": seed, "mechanism": mechanism, "strategy": strategy,
                     "engine/solver": metrics.get("mechanism", ""), "trace_id": metrics.get("trace_id", ""),
                     "run_dir": f"{results.name}/{config}/seed-{seed}", **flatten(metrics)})
    return runs


def ordered(seq):
    return list(dict.fromkeys(seq))


# --- Runs -----------------------------------------------------------------------------------------------------

def write_runs(ws, runs: list[dict]):
    ws.delete_rows(1, ws.max_row)
    header = ordered(k for run in runs for k in run)
    if len(header) > 702:
        raise SystemExit(f"{len(header)} columns: raise MAX_RUN_COL and rebuild with --fresh")
    if len(runs) + 1 > MAX_RUN_ROW:
        raise SystemExit(f"{len(runs)} runs: raise MAX_RUN_ROW and rebuild with --fresh")
    for c, name in enumerate(header, 1):
        cell = ws.cell(1, c, name)
        cell.font, cell.fill, cell.border = BOLD, HEAD, THIN
    for r, run in enumerate(runs, 2):
        for c, name in enumerate(header, 1):
            ws.cell(r, c, run.get(name)).font = BLUE
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = f"A1:{col(len(header))}{len(runs) + 1}"
    for c, name in enumerate(header, 1):
        ws.column_dimensions[col(c)].width = 24 if c <= 7 else max(12, min(len(name) + 2, 34))
    return header


# --- Settings and README --------------------------------------------------------------------------------------

def build_settings(ws):
    ws["A1"], ws["A1"].font = "Settings", TITLE
    ws["A2"], ws["A2"].font = "Yellow cells are inputs; every comparison sheet reads them.", NOTE
    rows = [
        ("Baseline config", DEFAULTS["baseline"], "Every config is compared with this one, seed by seed."),
        ("Reference strategy", DEFAULTS["strategy"],
         "Strategy effect: each config against the same mechanism with this strategy."),
        ("Reference mechanism", DEFAULTS["mechanism"],
         "Mechanism/solver effect: each config against this mechanism with the same strategy."),
    ]
    for r, (label, value, note) in enumerate(rows, 4):
        ws.cell(r, 1, label).font = BOLD
        cell = ws.cell(r, 2, value)
        cell.font, cell.fill = BLUE, INPUT
        ws.cell(r, 3, note).font = NOTE
    ws["A8"], ws["A8"].font = "Seeds compared", BOLD
    for i in range(SEED_SLOTS):
        cell = ws.cell(8, 2 + i, i + 1)
        cell.font, cell.fill = BLUE, INPUT
    ws["A9"], ws["A9"].font = ("A seed is used only where both the run and its reference exist; "
                               "clear or change these to compare other seeds."), NOTE
    ws.column_dimensions["A"].width = 22
    ws.column_dimensions["B"].width = 22


def build_readme(ws):
    lines = [
        ("Welfare comparison across configurations", TITLE),
        ("", PLAIN),
        ("What it holds", BOLD),
        ("Runs: one row per results/<config>/seed-<n>/metrics.json; nested metrics flattened to dotted names "
         "(welfare.realised, market.payments, bidders.alice.utility, ...).", PLAIN),
        ("Summary: one row per config (mechanism--strategy), one column per measure; each cell is the average over "
         "all seeds of the paired % change against the reference config (the Settings baseline by default). "
         "It reads every seed in Runs, so more seeds give a larger sample; n seeds = how many were paired. "
         "Measure names in its row 8 can be changed to any column of Runs.", PLAIN),
        ("Paired: the per-run changes behind Summary, one row per Runs row. Rebuilt by every export.", PLAIN),
        ("Settings: baseline config, reference strategy, reference mechanism and the seeds to compare "
         "(the seed list applies to the comparison sheets, not Summary).", PLAIN),
        ("Comparison sheets (Realised welfare, Achieved welfare, Custom metric): per config, the mean of the metric "
         "and the paired change against three references.", PLAIN),
        ("", PLAIN),
        ("How the change is computed", BOLD),
        ("For each seed s: change_s = metric(config, seed s) / metric(reference, seed s) - 1. "
         "Runs on the same seed share the task trace, so this removes trace-to-trace variation.", PLAIN),
        ("Avg % change = the plain average of change_s over the seeds where both runs exist; n = how many seeds. "
         "Negative = fall-off. A reference equal to 0 gives no value for that seed.", PLAIN),
        ("References: (1) the baseline config; (2) same mechanism, reference strategy (strategy effect); "
         "(3) reference mechanism, same strategy (mechanism/solver effect).", PLAIN),
        ("Config names are <mechanism>--<strategy>, as in configs/matrix.yaml.", PLAIN),
        ("", PLAIN),
        ("Adding runs", BOLD),
        ("Preferred: run `make xlsx` again. It rewrites Runs from results/ and adds new configs, mechanisms and "
         "strategies to the free slots of each comparison sheet; your settings and other edits stay.", PLAIN),
        ("By hand: paste rows at the bottom of Runs (column A config, column B seed, metric columns under the same "
         "headers), then type any new config name in a free row of column A of the comparison sheets, and any new "
         "mechanism / strategy in a free matrix label cell.", PLAIN),
        ("Formulas read Runs rows 2-10000 and columns A-ZZ, 60 configs, 10 seeds, 10x10 matrices.", PLAIN),
        ("", PLAIN),
        ("Legend", BOLD),
        ("Yellow fill: inputs you can change (metric name, settings, seed list, config / matrix labels).", PLAIN),
        ("Blue text: data copied from metrics.json or typed in. Black text: formulas. "
         "Green text: links to another sheet.", PLAIN),
        ("Matrix colours: red = below the reference, white = equal, green = above.", PLAIN),
    ]
    for r, (text, font) in enumerate(lines, 1):
        ws.cell(r, 1, text).font = font
    ws.cell(next(r for r, (t, _) in enumerate(lines, 1) if t.startswith("Yellow fill")), 1).fill = INPUT
    ws.column_dimensions["A"].width = 150


# --- Comparison sheets ----------------------------------------------------------------------------------------

# Per comparison block: (title, column of the reference config, first per-seed column)
BLOCKS = [("vs baseline config", "F", 16), ("vs same mechanism @ reference strategy", "I", 16 + SEED_SLOTS + 1),
          ("vs reference mechanism @ same strategy", "L", 16 + 2 * (SEED_SLOTS + 1))]
SUMMARY_COLS = {"F": ("G", "H"), "I": ("J", "K"), "L": ("M", "N")}   # reference col -> (avg %, n)
MATRIX_TOP = LAST + 4


def matrix_rows(k: int) -> tuple[int, int]:
    """Header row and first label row of matrix k (0: mean, 1-3: the three blocks)."""
    top = MATRIX_TOP + k * (MECH_SLOTS + 4)
    return top, top + 2


def build_compare(ws, metric: str, n_runs_cols: int):
    ws["A1"], ws["A1"].font = ws.title, TITLE
    ws["A2"] = ("Change on the same seed, averaged over seeds: run / reference - 1 (negative = fall-off). "
                "Change the metric in B5 to any column name of the Runs sheet.")
    ws["A2"].font = NOTE
    ws["A5"], ws["A5"].font = "Metric", BOLD
    ws["B5"], ws["B5"].font, ws["B5"].fill = metric, BLUE, INPUT
    ws["A6"], ws["A6"].font = "Its column in Runs", BOLD
    ws["B6"] = '=IFERROR(MATCH($B$5,Runs!$1:$1,0),"not found")'
    ws["A7"], ws["B7"] = "Baseline config", "=Settings!$B$4"
    ws["A8"], ws["B8"] = "Reference strategy", "=Settings!$B$5"
    ws["A9"], ws["B9"] = "Reference mechanism", "=Settings!$B$6"
    for r in (7, 8, 9):
        ws[f"A{r}"].font, ws[f"B{r}"].font = BOLD, GREEN
    dv = DataValidation(type="list", formula1=f"=Runs!$A$1:${MAX_RUN_COL}$1", allow_blank=False)
    dv.error, dv.showErrorMessage = "Pick a column name of the Runs sheet", False   # new metrics may be typed in
    ws.add_data_validation(dv)
    dv.add("B5")

    # Header rows: 11 = block titles, 12 = column names / seeds
    heads = {"A": "config", "B": "mechanism", "C": "strategy", "D": "runs", "E": "mean of metric",
             "F": "baseline", "G": "avg % vs baseline", "H": "n seeds",
             "I": "strategy reference", "J": "avg % (strategy effect)", "K": "n seeds",
             "L": "mechanism reference", "M": "avg % (mechanism effect)", "N": "n seeds"}
    for letter, text in heads.items():
        cell = ws[f"{letter}12"]
        cell.value, cell.font, cell.fill, cell.border = text, BOLD, HEAD, THIN
        cell.alignment = Alignment(wrap_text=True, vertical="bottom")
    ws["F11"], ws["I11"], ws["L11"] = BLOCKS[0][0], BLOCKS[1][0], BLOCKS[2][0]
    for letter in "FIL":
        ws[f"{letter}11"].font = BOLD
    for title, _, start in BLOCKS:
        c = ws.cell(11, start, f"per seed, {title}")
        c.font = BOLD
        for i in range(SEED_SLOTS):
            cell = ws.cell(12, start + i, f"=IF(Settings!{col(2 + i)}$8=\"\",\"\",Settings!{col(2 + i)}$8)")
            cell.font, cell.fill, cell.border = Font(name=FONT, bold=True, color="008000"), HEAD, THIN
            cell.number_format = '"seed "0'
            cell.alignment = Alignment(horizontal="center")

    for r in range(FIRST, LAST + 1):
        a = f"$A{r}"
        ws[f"A{r}"].fill = INPUT
        ws[f"A{r}"].font = BLUE
        ws[f"B{r}"] = f'=IF({a}="","",IFERROR(LEFT({a},FIND("--",{a})-1),""))'
        ws[f"C{r}"] = f'=IF({a}="","",IFERROR(MID({a},FIND("--",{a})+2,200),""))'
        ws[f"D{r}"] = f'=IF({a}="","",COUNTIF({CFG},{a}))'
        ws[f"E{r}"] = f'=IF(OR({a}="",N(D{r})=0,NOT(ISNUMBER($B$6))),"",IFERROR(AVERAGEIFS({METRIC},{CFG},{a}),""))'
        ws[f"F{r}"] = f'=IF({a}="","",Settings!$B$4)'
        ws[f"I{r}"] = f'=IF(OR({a}="",B{r}=""),"",B{r}&"--"&Settings!$B$5)'
        ws[f"L{r}"] = f'=IF(OR({a}="",C{r}=""),"",Settings!$B$6&"--"&C{r})'
        for letter in "FIL":
            ws[f"{letter}{r}"].font = GREEN
        ws[f"E{r}"].number_format = NUM
        for _, ref, start in BLOCKS:
            for i in range(SEED_SLOTS):
                s = f"{col(start + i)}$12"
                ws.cell(r, start + i, (
                    f'=IF(OR({a}="",${ref}{r}="",{s}="",NOT(ISNUMBER($B$6))),"",'
                    f'IF(OR(COUNTIFS({CFG},{a},{SEED},{s})=0,COUNTIFS({CFG},${ref}{r},{SEED},{s})=0),"",'
                    f'IFERROR(AVERAGEIFS({METRIC},{CFG},{a},{SEED},{s})'
                    f'/AVERAGEIFS({METRIC},{CFG},${ref}{r},{SEED},{s})-1,"")))'
                )).number_format = PCT
            span = f"{col(start)}{r}:{col(start + SEED_SLOTS - 1)}{r}"
            avg, n = SUMMARY_COLS[ref]
            ws[f"{avg}{r}"] = f'=IF(COUNT({span})=0,"",AVERAGE({span}))'
            ws[f"{avg}{r}"].number_format = PCT
            ws[f"{avg}{r}"].font = BOLD
            ws[f"{n}{r}"] = f'=IF({a}="","",COUNT({span}))'

    # Matrices: mechanism rows x strategy columns, looked up by "<mechanism>--<strategy>" in the config rows
    sources = [("Mean of metric", "E", NUM), ("Avg % change vs baseline config", "G", PCT),
               ("Avg % change vs same mechanism @ reference strategy (strategy effect)", "J", PCT),
               ("Avg % change vs reference mechanism @ same strategy (mechanism/solver effect)", "M", PCT)]
    _, label0 = matrix_rows(0)
    for k, (title, source, fmt) in enumerate(sources):
        top, first = matrix_rows(k)
        ws.cell(top, 1, title).font = BOLD
        corner = ws.cell(first - 1, 1, "mechanism \\ strategy")
        corner.font, corner.fill, corner.border = BOLD, HEAD, THIN
        for j in range(STRAT_SLOTS):
            cell = ws.cell(first - 1, 2 + j)
            cell.border = THIN
            if k == 0:
                cell.font, cell.fill = Font(name=FONT, bold=True, color="0000FF"), INPUT
            else:
                cell.value = f'=IF({col(2 + j)}${label0 - 1}="","",{col(2 + j)}${label0 - 1})'
                cell.font, cell.fill = Font(name=FONT, bold=True, color="008000"), HEAD
        for i in range(MECH_SLOTS):
            r = first + i
            label = ws.cell(r, 1)
            if k == 0:
                label.font, label.fill = Font(name=FONT, bold=True, color="0000FF"), INPUT
            else:
                label.value = f'=IF($A${label0 + i}="","",$A${label0 + i})'
                label.font = Font(name=FONT, bold=True, color="008000")
            for j in range(STRAT_SLOTS):
                m, s = f"$A{r}", f"{col(2 + j)}${first - 1}"
                cell = ws.cell(r, 2 + j, (
                    f'=IF(OR({m}="",{s}=""),"",IFERROR(INDEX(${source}${FIRST}:${source}${LAST},'
                    f'MATCH({m}&"--"&{s},$A${FIRST}:$A${LAST},0)),""))'))
                cell.number_format = fmt
        if fmt == PCT:
            ws.conditional_formatting.add(
                f"B{first}:{col(1 + STRAT_SLOTS)}{first + MECH_SLOTS - 1}",
                ColorScaleRule(start_type="num", start_value=-0.5, start_color="F8696B",
                               mid_type="num", mid_value=0, mid_color="FFFFFF",
                               end_type="num", end_value=0.5, end_color="63BE7B"))
    for _, _, start in BLOCKS:
        ws.conditional_formatting.add(
            f"{col(start)}{FIRST}:{col(start + SEED_SLOTS - 1)}{LAST}",
            ColorScaleRule(start_type="num", start_value=-0.5, start_color="F8696B", mid_type="num", mid_value=0,
                           mid_color="FFFFFF", end_type="num", end_value=0.5, end_color="63BE7B"))

    widths = {"A": 30, "B": 14, "C": 13, "D": 6, "E": 16, "F": 22, "G": 12, "H": 7, "I": 24, "J": 13, "K": 7,
              "L": 24, "M": 13, "N": 7, "O": 3}
    for letter, w in widths.items():
        ws.column_dimensions[letter].width = w
    for _, _, start in BLOCKS:
        for i in range(SEED_SLOTS):
            ws.column_dimensions[col(start + i)].width = 9
        ws.column_dimensions[col(start + SEED_SLOTS)].width = 3
    ws.row_dimensions[12].height = 30
    ws.freeze_panes = f"B{FIRST}"


def fill_slots(ws, cells: list, wanted: list[str]):
    """Write each wanted label not yet present into the first empty cell, in order."""
    present = {c.value for c in cells if c.value not in (None, "")}
    free = (c for c in cells if c.value in (None, ""))
    added = []
    for name in wanted:
        if name in present:
            continue
        cell = next(free, None)
        if cell is None:
            print(f"  {ws.title}: no free slot for {name!r}; rebuild with --fresh after raising the slot count")
            continue
        cell.value = name
        added.append(name)
    return added


def update_labels(ws, runs: list[dict]):
    configs = ordered(sorted(r["config"] for r in runs))
    mechanisms = ordered(r["mechanism"] for r in sorted(runs, key=lambda r: r["mechanism"]))
    strategies = ordered(r["strategy"] for r in sorted(runs, key=lambda r: r["strategy"]))
    _, first = matrix_rows(0)
    added = fill_slots(ws, [ws.cell(r, 1) for r in range(FIRST, LAST + 1)], configs)
    added += fill_slots(ws, [ws.cell(first + i, 1) for i in range(MECH_SLOTS)], mechanisms)
    added += fill_slots(ws, [ws.cell(first - 1, 2 + j) for j in range(STRAT_SLOTS)], strategies)
    return added


# --- Summary and Paired ---------------------------------------------------------------------------------------

SUMMARY = "Summary"
PAIRED = "Paired"
SUMMARY_MEASURES = [
    "welfare.realised", "welfare.achieved", "welfare.efficiency_realised", "allocation_rate",
    "market.payments", "market.submitter_surplus", "market.bidder_utility", "market.overpayment_ratio",
    "qos.time_to_award_s.mean", "qos.turnaround_s.mean", "qos.completion_rate",
    "qos.throughput_tasks_per_min", "qos.energy_kwh_per_task",
]
MEASURE_SLOTS = 25           # measure columns in Summary (defaults first, the rest free)
PAIRED_SLACK = 200           # Paired rows beyond the exported runs, for rows pasted into Runs by hand
S_HEAD, S_IDX, S_FIRST = 8, 9, 10   # Summary: measure names, their Runs column, first config row
S_LAST = S_FIRST + CONFIG_SLOTS - 1
S_MEASURE0 = 5               # column E: first measure
P_MEASURE0 = 4               # column D of Paired: first measure


def build_summary(ws):
    ws["A1"], ws["A1"].font = "Summary: average % change against the reference config, over all seeds", TITLE
    ws["A2"] = ("Each cell: for every seed where both this config and the reference config have a run, "
                "change = run / reference run on that seed - 1; the cell is the plain average of those changes.")
    ws["A3"] = ("Every seed in Runs is used (not only those in Settings), so more seeds simply give a larger sample. "
                "Per-run changes are on the Paired sheet. Measure names in row 8 can be any column name of Runs.")
    ws["A2"].font = ws["A3"].font = NOTE
    ws["A5"], ws["A5"].font = "Reference config", BOLD
    ws["B5"] = "=Settings!$B$4"
    ws["B5"].font, ws["B5"].fill = GREEN, INPUT
    ws["C5"], ws["C5"].font = "Linked to the baseline in Settings; type a config name here to override.", NOTE

    for letter, text in {"A": "config", "B": "mechanism", "C": "strategy", "D": "n seeds"}.items():
        cell = ws[f"{letter}{S_HEAD}"]
        cell.value, cell.font, cell.fill, cell.border = text, BOLD, HEAD, THIN
        cell.alignment = Alignment(wrap_text=True, vertical="bottom")
    ws.cell(S_IDX, 1, "its column in Runs").font = NOTE
    for j in range(MEASURE_SLOTS):
        c = S_MEASURE0 + j
        head = ws.cell(S_HEAD, c, SUMMARY_MEASURES[j] if j < len(SUMMARY_MEASURES) else None)
        head.font, head.fill, head.border = Font(name=FONT, bold=True, color="0000FF"), INPUT, THIN
        head.alignment = Alignment(wrap_text=True, vertical="bottom")
        h = f"{col(c)}${S_HEAD}"
        idx = ws.cell(S_IDX, c, f'=IF({h}="","",IFERROR(MATCH({h},Runs!$1:$1,0),"not found"))')
        idx.font, idx.alignment = NOTE, Alignment(horizontal="center")
        ws.column_dimensions[col(c)].width = 15

    pa, pc = f"{PAIRED}!$A$2:$A${MAX_RUN_ROW}", f"{PAIRED}!$C$2:$C${MAX_RUN_ROW}"
    for r in range(S_FIRST, S_LAST + 1):
        a = f"$A{r}"
        ws[f"A{r}"].fill, ws[f"A{r}"].font = INPUT, BLUE
        ws[f"B{r}"] = f'=IF({a}="","",IFERROR(LEFT({a},FIND("--",{a})-1),""))'
        ws[f"C{r}"] = f'=IF({a}="","",IFERROR(MID({a},FIND("--",{a})+2,200),""))'
        ws[f"D{r}"] = f'=IF({a}="","",SUMIFS({pc},{pa},{a}))'
        for j in range(MEASURE_SLOTS):
            p = col(P_MEASURE0 + j)
            cell = ws.cell(r, S_MEASURE0 + j, (
                f'=IF(OR({a}="",{col(S_MEASURE0 + j)}${S_HEAD}=""),"",'
                f'IFERROR(AVERAGEIFS({PAIRED}!${p}$2:${p}${MAX_RUN_ROW},{pa},{a}),""))'))
            cell.number_format, cell.font = PCT, PLAIN
    ws.conditional_formatting.add(
        f"{col(S_MEASURE0)}{S_FIRST}:{col(S_MEASURE0 + MEASURE_SLOTS - 1)}{S_LAST}",
        ColorScaleRule(start_type="num", start_value=-0.5, start_color="F8696B", mid_type="num", mid_value=0,
                       mid_color="FFFFFF", end_type="num", end_value=0.5, end_color="63BE7B"))
    for letter, w in {"A": 30, "B": 14, "C": 13, "D": 8}.items():
        ws.column_dimensions[letter].width = w
    ws.row_dimensions[S_HEAD].height = 45
    ws.freeze_panes = f"{col(S_MEASURE0)}{S_FIRST}"


def write_paired(ws, n_runs: int):
    """One row per Runs row: the run's change against the reference run on the same seed, per Summary measure."""
    ws.delete_rows(1, ws.max_row)
    heads = ["config", "seed", "reference run on seed"]
    for c, text in enumerate(heads, 1):
        cell = ws.cell(1, c, text)
        cell.font, cell.fill, cell.border = BOLD, HEAD, THIN
    for j in range(MEASURE_SLOTS):
        cell = ws.cell(1, P_MEASURE0 + j, f'=IF({SUMMARY}!{col(S_MEASURE0 + j)}${S_HEAD}="","",'
                                          f'{SUMMARY}!{col(S_MEASURE0 + j)}${S_HEAD})')
        cell.font, cell.fill, cell.border = Font(name=FONT, bold=True, color="008000"), HEAD, THIN
        ws.column_dimensions[col(P_MEASURE0 + j)].width = 15
    ref = f"{SUMMARY}!$B$5"
    last = min(n_runs + 1 + PAIRED_SLACK, MAX_RUN_ROW)
    for i in range(2, last + 1):
        ws[f"A{i}"] = f'=IF(Runs!$A{i}="","",Runs!$A{i})'
        ws[f"B{i}"] = f'=IF($A{i}="","",Runs!$B{i})'
        ws[f"C{i}"] = f'=IF($A{i}="","",IF(COUNTIFS({CFG},{ref},{SEED},$B{i})>0,1,0))'
        for j in range(MEASURE_SLOTS):
            k = f"{SUMMARY}!{col(S_MEASURE0 + j)}${S_IDX}"
            own = f"INDEX(Runs!$A{i}:${MAX_RUN_COL}{i},1,{k})"
            base = (f"AVERAGEIFS(INDEX(Runs!$A$2:${MAX_RUN_COL}${MAX_RUN_ROW},0,{k}),"
                    f"{CFG},{ref},{SEED},$B{i})")
            ws.cell(i, P_MEASURE0 + j, (
                f'=IF(OR($A{i}="",$C{i}<>1,NOT(ISNUMBER({k}))),"",'
                f'IF(NOT(ISNUMBER({own})),"",IFERROR({own}/{base}-1,"")))')).number_format = PCT
    ws.freeze_panes = f"{col(P_MEASURE0)}2"
    ws.column_dimensions["A"].width = 30
    ws.column_dimensions["C"].width = 12
    ws.row_dimensions[1].height = 45
    for c in range(1, P_MEASURE0 + MEASURE_SLOTS):
        ws.cell(1, c).alignment = Alignment(wrap_text=True, vertical="bottom")


def ensure_summary(wb, runs: list[dict]):
    """Create Summary if missing, add new configs to its free rows, and rebuild Paired for the current runs."""
    if SUMMARY not in wb.sheetnames:
        build_summary(wb.create_sheet(SUMMARY, wb.sheetnames.index("Runs") + 1))
    configs = ordered(sorted(r["config"] for r in runs))
    ws = wb[SUMMARY]
    added = fill_slots(ws, [ws.cell(r, 1) for r in range(S_FIRST, S_LAST + 1)], configs)
    paired = wb[PAIRED] if PAIRED in wb.sheetnames else wb.create_sheet(PAIRED)
    write_paired(paired, len(runs))
    return added


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results", type=Path, default=ROOT / "results")
    ap.add_argument("--out", type=Path, default=ROOT / "results" / "welfare_comparison.xlsx")
    ap.add_argument("--fresh", action="store_true", help="rebuild the workbook, dropping edits made in it")
    args = ap.parse_args()

    runs = load_runs(args.results)
    if not runs:
        raise SystemExit(f"no metrics.json under {args.results}")

    if args.out.exists() and not args.fresh:
        wb = load_workbook(args.out)
        header = write_runs(wb["Runs"], runs)
        for name, _ in COMPARE_SHEETS:
            if name in wb.sheetnames:
                added = update_labels(wb[name], runs)
                if added:
                    print(f"  {name}: added {', '.join(added)}")
        added = ensure_summary(wb, runs)
        if added:
            print(f"  {SUMMARY}: added {', '.join(added)}")
        print(f"refreshed {args.out}: {len(runs)} runs, {len(header)} columns")
    else:
        wb = Workbook()
        build_readme(wb.active)
        wb.active.title = "README"
        build_settings(wb.create_sheet("Settings"))
        header = write_runs(wb.create_sheet("Runs"), runs)
        for name, metric in COMPARE_SHEETS:
            ws = wb.create_sheet(name)
            build_compare(ws, metric, len(header))
            update_labels(ws, runs)
        ensure_summary(wb, runs)
        wb.active = wb.sheetnames.index(COMPARE_SHEETS[0][0])
        print(f"wrote {args.out}: {len(runs)} runs, {len(header)} columns")
    wb.save(args.out)


if __name__ == "__main__":
    main()
