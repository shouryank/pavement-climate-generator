# --- Leap year offset mapping helpers ---
def is_leap(y):
    return y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)

def years_after_leap(year):
    prev_leap = year
    while not is_leap(prev_leap):
        prev_leap -= 1
    return year - prev_leap

def match_year_leap_aware(target_year, baseline_years):
    """
    Map target year to baseline year with proper leap year alignment.
    Always finds a baseline year with the same leap year offset as the target year.
    
    Args:
        target_year: The year to generate (e.g., 2025, 2062)
        baseline_years: Sorted list of available years in baseline HCD
    
    Returns:
        The baseline year to use as template (maintains leap year alignment)
    """
    if not baseline_years:
        return None
    
    target_offset = years_after_leap(target_year)
    
    # Find all baseline years with matching leap year offset
    matching_years = [y for y in baseline_years if years_after_leap(y) == target_offset]
    
    if matching_years:
        # If we have exact offset matches, prefer the earliest one for consistency
        return matching_years[0]
    
    # Fallback: find the closest offset match (should rarely happen with full baseline)
    best_year = baseline_years[0]
    best_diff = abs(years_after_leap(best_year) - target_offset)
    
    for y in baseline_years:
        offset_diff = abs(years_after_leap(y) - target_offset)
        if offset_diff < best_diff:
            best_diff = offset_diff
            best_year = y
    
    return best_year
import re
from csv import reader as csv_reader
from datetime import date, timedelta
from pathlib import Path
from math import asin, cos, isfinite, isnan, radians, sin, sqrt
from calendar import monthrange
from os import replace
from tempfile import NamedTemporaryFile

from operation_control import check_cancelled

# Zero-based HCD column positions, counted from the left.
# Keep these explicit so additional columns appended to a source HCD do not
# change which fields the generator reads and updates.
HCD_TIMESTAMP_COL = 0
HCD_TEMPERATURE_COL = 1
HCD_PRECIPITATION_COL = 4

# ----------------------------
# Helpers
# ----------------------------

def _haversine_miles(lat1, lon1, lat2, lon2):
    """Return great-circle distance in miles between two latitude/longitude points."""
    earth_radius_mi = 3958.7613
    lat1_rad = radians(lat1)
    lat2_rad = radians(lat2)
    dlat = lat2_rad - lat1_rad
    dlon = radians(lon2 - lon1)
    a = (
        sin(dlat / 2.0) ** 2
        + cos(lat1_rad) * cos(lat2_rad) * sin(dlon / 2.0) ** 2
    )
    return 2.0 * earth_radius_mi * asin(sqrt(min(1.0, a)))


def _nearest_row(values_2d, target_lon, target_lat):
    """
    values_2d: list of rows; each row starts with [lon, lat, v1, v2, ...]
    Return the row (list[str] or floats) whose (lon,lat) is closest to target.
    """
    best = None
    bestd = 1e99
    for r in values_2d:
        try:
            lon = float(r[0]); lat = float(r[1])
        except Exception:
            continue
        d = _haversine_miles(target_lat, target_lon, lat, lon)
        if d < bestd:
            bestd = d; best = r
    return best


def _nearest_rows(values_2d, target_lon, target_lat, count=1):
    """
    Return the nearest `count` rows using Haversine great-circle distance.
    """
    ranked = []
    for r in values_2d:
        try:
            lon = float(r[0])
            lat = float(r[1])
        except Exception:
            continue
        d = _haversine_miles(target_lat, target_lon, lat, lon)
        ranked.append((d, r))
    ranked.sort(key=lambda item: item[0])
    return [row for _, row in ranked[:max(1, int(count))]]

def _read_daily_series_for_cell(txt_path, target_lon, target_lat):
    """
    Read a LOCA/CMIP daily file (one row per grid cell: lon,lat,day1,...,dayN)
    and return the float array for the closest (lon,lat) row (excluding the first two columns).
    """
    rows = []
    with open(txt_path, "r", encoding="utf-8", errors="ignore") as f:
        reader = csv_reader(f, delimiter="\t")
        for line in reader:
            parts = line if len(line) > 1 else (line[0].split() if line else [])
            if parts:
                rows.append(parts)
    row = _nearest_row(rows, target_lon, target_lat)
    if not row:
        raise ValueError(f"No row found in {txt_path} for target lon/lat")
    try:
        out = [float(value) for value in row[2:]]
    except ValueError as exc:
        raise ValueError(f"Invalid daily value at {row[:2]} in {txt_path}.") from exc
    if not out or not all(map(isfinite, out)):
        raise ValueError(f"Missing or non-finite daily values at {row[:2]} in {txt_path}.")
    
    # Debug output for precipitation files
    if 'pr' in str(txt_path).lower():
        actual_lon = float(row[0])
        actual_lat = float(row[1])
        distance = _haversine_miles(target_lat, target_lon, actual_lat, actual_lon)
        print(f"DEBUG PR: Target=(lon={target_lon}, lat={target_lat}) Selected=(lon={actual_lon}, lat={actual_lat}) Distance={distance:.3f} mi")
        # Count non-zero precipitation days
        non_zero_count = sum(1 for x in row[2:] if float(x) > 0.0)
        print(f"DEBUG PR: Non-zero precip days in model file: {non_zero_count} out of {len(row[2:])} days")
        # Show first few precipitation values
        first_values = [float(x) for x in row[2:10]]
        print(f"DEBUG PR: First 10 days precipitation (mm/day): {first_values}")
    
    return out


def nearest_grid_points_from_file(txt_path, target_lon, target_lat, count=1):
    """
    Inspect a LOCA/CMIP daily grid text file and return the nearest grid cells
    to the requested target point.
    """
    rows = []
    with open(txt_path, "r", encoding="utf-8", errors="ignore") as f:
        reader = csv_reader(f, delimiter="\t")
        for line in reader:
            parts = line if len(line) > 1 else (line[0].split() if line else [])
            if parts:
                rows.append(parts)

    nearest = _nearest_rows(rows, float(target_lon), float(target_lat), count=count)
    result = []
    for row in nearest:
        try:
            lon = float(row[0])
            lat = float(row[1])
        except Exception:
            continue
        result.append({"lon": lon, "lat": lat})
    return result

def _wet_mask_from_baseline_day(
        baseline_24_rows, precip_col_index=HCD_PRECIPITATION_COL):
    """
    Return list[bool] length 24: True if that hour was wet in the baseline HCD.
    Accepts rows as raw CSV strings *or* lists already split by comma.
    """
    mask = []
    for row in baseline_24_rows:
        # accept str or list
        if isinstance(row, str):
            parts = row.split(',')
        else:
            parts = row  # already a list of columns
        try:
            pv = float(parts[precip_col_index])
        except Exception:
            pv = 0.0
        mask.append(pv > 0.0)

    if len(mask) != 24:
        mask = (mask + [False] * 24)[:24]
    return mask

def _month_key(dt):
    return dt.year * 100 + dt.month

def _compute_projected_monthly_means(year, pr_daily):
    """
    pr_daily: list/array of daily totals already converted to inches/day.
    Returns dict {YYYYMM: mean_inches_per_day}.
    The input pr_daily is already in inches/day, so we just compute the monthly averages.
    """
    means = {}
    idx = 0
    for m in range(1, 12 + 1):
        nd = monthrange(year, m)[1]
        vals = [float(pr_daily[idx + i]) for i in range(nd) if not isnan(pr_daily[idx + i])]
        # Data is already in inches/day, just compute the mean
        monthly_mean_inch_per_day = (sum(vals) / len(vals)) if vals else 0.0
        means[year * 100 + m] = monthly_mean_inch_per_day
        idx += nd
    return means

def _compute_baseline_monthly_means_from_template(hourly_lines, year, start_position=0):
    """
    Walks through the baseline hourly template in 24-line chunks (wrapping as needed)
    and computes baseline monthly mean daily precip for the target year.
    Returns dict {YYYYMM: mean_inches_per_day} — the function sums hourly
    precipitation values (which are assumed to be in inches/hour in the HCD)
    to produce daily totals (inches/day) and then averages them per month.
    """
    pos = start_position
    monthly_sum = {year * 100 + m: 0.0 for m in range(1, 13)}
    monthly_cnt = {year * 100 + m: 0   for m in range(1, 13)}
    for m in range(1, 13):
        nd = monthrange(year, m)[1]
        for _ in range(nd):
            if pos + 24 > len(hourly_lines):
                pos = 0
            chunk = hourly_lines[pos:pos+24]
            pos += 24
            # sum baseline precip for this template day
            day_total = 0.0
            for ln in chunk:
                parts = ln.split(',')
                try:
                    day_total += float(parts[HCD_PRECIPITATION_COL])
                except Exception:
                    pass
            k = year * 100 + m
            monthly_sum[k] += day_total
            monthly_cnt[k] += 1
    means = {}
    for k in monthly_sum:
        means[k] = (monthly_sum[k] / monthly_cnt[k]) if monthly_cnt[k] > 0 else 0.0
    return means

def processing_data(data, tasmax, tasmin, pr_daily,
                    rbm_mean_day=None, rpm_mean_day=None, timestamps=None,
                    enforce_wet_mask=True, debug_date=None):
    """
    Morph a 24-line 'hourly' comma-block, preserving column layout.

    Overwrites:
      col[HCD_TIMESTAMP_COL]     -> YYYYMMDDHH (if timestamps provided)
      col[HCD_TEMPERATURE_COL]   -> recalibrated temperature for this hour
      col[HCD_PRECIPITATION_COL] -> recalibrated precipitation for this hour
    Inputs:
      pr_daily      : model daily precip for this day (inches/day)
      rbm_mean_day  : baseline monthly mean daily precip for this month (inches/day)
      rpm_mean_day  : projected monthly mean daily precip for this month (inches/day)
      enforce_wet_mask: if True, keeps baseline dry hours at 0 after morphing
    """
    temps, precs, rows = [], [], []
    for line in data:
        l = line.split(',')
        if len(l) <= max(HCD_TEMPERATURE_COL, HCD_PRECIPITATION_COL):
            continue
        try:
            t = float(l[HCD_TEMPERATURE_COL])
            p = float(l[HCD_PRECIPITATION_COL])
        except Exception:
            t = 0.0; p = 0.0
        temps.append(t); precs.append(p); rows.append(l)

    # --- Temperature MIOMM ---
    Tbmax, Tbmin = max(temps), min(temps)
    temp_span = Tbmax - Tbmin
    temp_factor = (tasmax - tasmin) / temp_span if temp_span != 0 else 1.0

    # --- Precip scaling with monthly means ---
    # Simple scaling: new_p = factor * baseline_p
    # where factor = projected_monthly_mean / baseline_monthly_mean
    if rbm_mean_day is None or rpm_mean_day is None:
        # Fallback to daily scaling if monthly means not available
        baseline_daily_sum = sum(precs)  # inches/day
        factor = (pr_daily / baseline_daily_sum) if baseline_daily_sum > 0 else 0.0
        def _morph_hour(p_hr):
            return factor * p_hr
    else:
        # Use monthly means for scaling factor
        factor = (rpm_mean_day / rbm_mean_day) if rbm_mean_day > 0 else 0.0
        def _morph_hour(p_hr):
            return factor * p_hr

    # Debug output
    if debug_date and pr_daily > 0.0:
        baseline_daily_sum = sum(precs)  # sum of inches/hour over 24 hours = inches/day
        print(f"\n  === PRECIP DEBUG for {debug_date} ===")
        print(f"  Model pr_daily: {pr_daily:.6f} inches/day")
        print(f"  Baseline daily sum (24hr): {baseline_daily_sum:.6f} inches (sum of hourly values)")
        print(f"  Baseline has {sum(1 for p in precs if p > 0)} wet hours out of 24")
        print(f"  Baseline monthly mean (rbm): {rbm_mean_day:.6f} inches/day")
        print(f"  Projected monthly mean (rpm): {rpm_mean_day:.6f} inches/day")
        print(f"  Scaling factor (rpm/rbm): {factor:.6f}")

    out = []
    hourly_pr = []
    for i, l in enumerate(rows):
        try:
            t = float(l[HCD_TEMPERATURE_COL])
            p = float(l[HCD_PRECIPITATION_COL])
        except Exception:
            t = 0.0; p = 0.0

        if timestamps is not None and len(l) > HCD_TIMESTAMP_COL:
            l[HCD_TIMESTAMP_COL] = str(timestamps[i])

        # temperature
        l[HCD_TEMPERATURE_COL] = f"{temp_factor * (t - Tbmin) + tasmin:.3f}"

        # precip (simple scaling with no conditions)
        new_p = _morph_hour(p)
        hourly_pr.append(new_p)

        l[HCD_PRECIPITATION_COL] = f"{new_p:.6f}"
        out.append(','.join(l))

    # NO renormalization - just use monthly scaling
    # The monthly means already account for the model's precipitation distribution
    
    if debug_date and pr_daily > 0.0:
        final_sum = sum(hourly_pr)
        wet_hours_out = sum(1 for p in hourly_pr if p > 0)
        print(f"  After monthly scaling: sum(hourly_pr) = {final_sum:.6f} inches")
        print(f"  Output has {wet_hours_out} wet hours out of 24")

    return out

def paths_for_year(year: int, model_base: Path, model_name: str, scenario: str):
    base = Path(model_base).resolve()
    prefix = f"output-{model_name}_{scenario}"
    tasmax = base / f"{prefix}_tasmax_{year}.txt"
    tasmin = base / f"{prefix}_tasmin_{year}.txt"
    pr     = base / f"{prefix}_pr_{year}.txt"
    return tasmax, tasmin, pr


def _build_model_file_index(model_base: Path, model_name=None, scenario=None):
    base = Path(model_base).resolve()
    expected = f"{model_name or base.name}_{scenario or base.parent.name}".casefold()
    index = {}
    for path in base.glob("output-*.txt"):
        stem = path.stem
        if not stem.startswith("output-"):
            continue

        parts = stem[len("output-"):].rsplit("_", 2)
        if len(parts) != 3:
            continue

        label, variable, year_text = parts
        if label.casefold() != expected:
            continue
        if variable not in {"tasmax", "tasmin", "pr"}:
            continue

        try:
            year = int(year_text)
        except ValueError:
            continue

        index.setdefault(year, {})[variable] = path

    return index


def available_years_for_model(model_base: Path, required_vars=None):
    index = _build_model_file_index(model_base)
    if not required_vars:
        return sorted(index.keys())

    required = set(required_vars)
    years = [year for year, paths in index.items() if required.issubset(paths.keys())]
    return sorted(years)


def resolve_paths_for_year(year: int, model_base: Path, model_name: str, scenario: str):
    tasmax, tasmin, pr = paths_for_year(year, model_base, model_name, scenario)
    if tasmax.exists() and tasmin.exists() and pr.exists():
        return tasmax, tasmin, pr

    index = _build_model_file_index(model_base, model_name, scenario)
    year_paths = index.get(year, {})
    keys = ("tasmax", "tasmin", "pr")
    missing = [key for key in keys if key not in year_paths]
    if missing:
        raise ValueError(
            f"Missing {scenario} / {model_name} inputs for {year}: "
            f"{', '.join(missing)} in {model_base}. Check the scenario in the filenames."
        )
    return tuple(year_paths[key] for key in keys)


def determine_model_year_range(model_base: Path) -> tuple[int, int]:
    """Return the complete, contiguous range for the scenario and model folder."""
    index = _build_model_file_index(model_base)
    if not index:
        raise ValueError(
            f"No files match the scenario/model in {model_base}. "
            "Check the scenario in the filenames."
        )
    start, end = min(index), max(index)
    missing = [
        year for year in range(start, end + 1)
        if not {"tasmax", "tasmin", "pr"}.issubset(index.get(year, {}))
    ]
    if missing:
        raise ValueError(f"Missing climate inputs in {model_base} for years: {missing}.")
    return start, end

def require_target_coordinates(longitude, latitude, label="climate model lookup"):
    """Require a valid location before selecting a model grid cell."""
    try:
        lon, lat = float(longitude), float(latitude)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Longitude and latitude are required for {label}.") from exc
    if not (isfinite(lon) and isfinite(lat) and -180 <= lon <= 180 and -90 <= lat <= 90):
        raise ValueError(f"Longitude or latitude is invalid for {label}.")
    return lon, lat


def load_daily_series_for_year(year: int, model_base: Path, model_name: str, scenario: str,
                               target_lon: float | None = None, target_lat: float | None = None):
    """
    Loads tasmax/tasmin/pr daily series for the specific year, selecting the NEAREST grid cell
    to the supplied longitude and latitude. Returns (tmax_vals, tmin_vals, pr_vals, n_days).
    """
    lon, lat = require_target_coordinates(target_lon, target_lat)
    tasmax_path, tasmin_path, pr_path = resolve_paths_for_year(year, model_base, model_name, scenario)
    tmax_vals = _read_daily_series_for_cell(tasmax_path, lon, lat)
    tmin_vals = _read_daily_series_for_cell(tasmin_path, lon, lat)
    pr_vals   = _read_daily_series_for_cell(pr_path,     lon, lat)
    n_days = min(len(tmax_vals), len(tmin_vals), len(pr_vals))
    
    # Convert model temps from °C (LOCA) to °F to match HCD units used downstream
    try:
        tmax_vals = [float(v) * 9.0/5.0 + 32.0 for v in tmax_vals]
    except Exception:
        # if conversion fails for any reason, fall back to original list
        pass
    try:
        tmin_vals = [float(v) * 9.0/5.0 + 32.0 for v in tmin_vals]
    except Exception:
        pass
        
    # Convert precipitation from mm/day to inches/day
    MM_TO_INCH = 0.03937007874
    try:
        pr_vals = [float(v) * MM_TO_INCH for v in pr_vals]
    except Exception:
        pass

    return tmax_vals, tmin_vals, pr_vals, n_days

def parse_hcd_segments(hcd_in_path: str):
    """
    Parses the HCD file into 'segments' per year:
    segments: list of tuples (year, start_idx, end_idx_exclusive)
    """
    with open(hcd_in_path, 'r', encoding='utf-8', errors='ignore') as fin:
        lines = [ln.rstrip('\n') for ln in fin]

    year_idxs = []
    for i, ln in enumerate(lines):
        m = re.fullmatch(r"\s*(\d{4})\s*", ln)
        if m:
            year_idxs.append((i, int(m.group(1))))

    segments = []  # (year, start_idx, end_idx_exclusive)
    for j, (idx, yr) in enumerate(year_idxs):
        start = idx
        end = year_idxs[j+1][0] if j+1 < len(year_idxs) else len(lines)
        segments.append((yr, start, end))

    return lines, segments

# ----------------------------
# Main transformer
# ----------------------------
def calculate_temperature(hcd_in_path, hcd_out_path, MODEL_BASE,
                          MODEL_NAME, SCENARIO,
                          TARGET_START_YEAR=2025, TARGET_END_YEAR=2099,
                          TARGET_LONGITUDE: float | None = None, TARGET_LATITUDE: float | None = None,
                          PROGRESS_CB=None, cancel_event=None):
    target_lon, target_lat = require_target_coordinates(
        TARGET_LONGITUDE, TARGET_LATITUDE, "HCD generation"
    )
    # 1) Read the whole file and keep ONLY hourly (comma) lines
    with open(hcd_in_path, 'r', encoding='utf-8', errors='ignore') as fin:
        all_lines = [ln.rstrip('\n') for ln in fin]

    hourly_lines = [ln for ln in all_lines if ln.split(",", 1)[0].isdigit() and ',' in ln]
    if not hourly_lines:
        raise ValueError("No hourly (comma-separated) lines found in input HCD.")

    # Extract years directly from hourly line timestamps
    template_year_map = {}
    for line in hourly_lines:
        try:
            year = int(line[:4])  # First 4 chars of timestamp are year
            if year not in template_year_map:
                template_year_map[year] = []
            template_year_map[year].append(line)
        except Exception:
            continue

    # 2) Walk years; prepare monthly means for precip (baseline & projected)
    out_lines = []

    template_years = [
        year for year, rows in sorted(template_year_map.items())
        if len(rows) == (366 if is_leap(year) else 365) * 24
        and all(
            line.split(",", 1)[0]
            == f"{date(year, 1, 1) + timedelta(days=index // 24):%Y%m%d}{index % 24:02d}"
            for index, line in enumerate(rows)
        )
    ]
    if not template_years:
        raise ValueError("The source HCD contains no complete hourly calendar years.")

    for current_year in range(TARGET_START_YEAR, TARGET_END_YEAR + 1):
        check_cancelled(cancel_event)
        tmax_vals, tmin_vals, pr_vals, n_days = load_daily_series_for_year(
            current_year, MODEL_BASE, MODEL_NAME, SCENARIO,
            target_lon=target_lon, target_lat=target_lat
        )
        year_start = date(current_year, 1, 1)
        expected_days = 366 if is_leap(current_year) else 365
        if not (len(tmax_vals) == len(tmin_vals) == len(pr_vals) == expected_days):
            raise ValueError(f"Expected {expected_days} daily model values per variable for {current_year}.")
        proj_month_means = _compute_projected_monthly_means(current_year, pr_vals)
        
        # Debug output for January 2025
        if current_year == 2025:
            jan_key = current_year * 100 + 1
            print(f"\nDEBUG January 2025 PR data:")
            print(f"  First 31 daily values (inches/day): {pr_vals[:31]}")
            print(f"  Sum of first 31 days: {sum(pr_vals[:31]):.6f} inches")
            print(f"  Projected monthly mean (rpm): {proj_month_means.get(jan_key, 0.0):.6f} inches/day")

        # Match by calendar type and rotate through the complete baseline years.
        # The target calendar year alone determines the mapping for any run.
        eligible = [year for year in template_years if is_leap(year) == is_leap(current_year)]
        if not eligible:
            raise ValueError(f"No complete source HCD year matches the calendar for {current_year}.")
        matching = [
            year for year in eligible if years_after_leap(year) == years_after_leap(current_year)
        ] or eligible
        sel_year = matching[((current_year - matching[0]) // 4) % len(matching)]
        print(f"Year {current_year} -> baseline {sel_year}")
        template_hours = template_year_map[sel_year]
        base_month_means = _compute_baseline_monthly_means_from_template(template_hours, current_year)

        # Debug output for January baseline
        if current_year == 2025:
            jan_key = current_year * 100 + 1
            print(f"  Baseline monthly mean (rbm): {base_month_means.get(jan_key, 0.0):.6f} inches/day")
            base_january = base_month_means.get(jan_key, 0.0)
            if base_january > 0:
                print(f"  Multiplication ratio: {proj_month_means.get(jan_key, 0.0) / base_january:.6f}\n")

        # iterate through days using this template_hours list, starting from Jan 1st
        for day_cnt in range(n_days):
            check_cancelled(cancel_event)
            pos = day_cnt * 24
            chunk = template_hours[pos:pos+24]

            # Debug output for first few days
            if day_cnt <= 2:
                this_day = year_start + timedelta(days=day_cnt)
                first_hour_timestamp = chunk[0].split(',')[0] if chunk and ',' in chunk[0] else 'INVALID'
                expected_timestamp = f"{this_day:%Y%m%d}00"
                print(f"  Day {day_cnt} ({this_day.strftime('%Y-%m-%d')}): pos={pos}, using {first_hour_timestamp}, expected {expected_timestamp}")

            this_day = year_start + timedelta(days=day_cnt)
            yyyymm = _month_key(this_day)

            # Build YYYYMMDDHH stamps for this day (00..23)
            ts_24 = [f"{this_day:%Y%m%d}{h:02d}" for h in range(24)]

            # Monthly means for this month
            rbm = base_month_means.get(yyyymm, 0.0)   # baseline monthly mean (inches/day)
            rpm = proj_month_means.get(yyyymm, 0.0)   # projected monthly mean (inches/day)

            # Debug output for monthly precipitation - print once per month
            if day_cnt == 0 or (day_cnt > 0 and _month_key(year_start + timedelta(days=day_cnt-1)) != yyyymm):
                month_name = this_day.strftime("%B %Y")
                baseline_month_name = this_day.replace(year=sel_year).strftime("%B %Y")
                days_in_month = monthrange(this_day.year, this_day.month)[1]
                baseline_total = rbm * days_in_month
                projected_total = rpm * days_in_month
                ratio = rpm / rbm if rbm > 0 else 0.0
                print(f"\n{month_name} -> {baseline_month_name}:")
                print(f"  Baseline total:  {baseline_total:8.4f} inches/month ({rbm:.6f} inches/day)")
                print(f"  Projected total: {projected_total:8.4f} inches/month ({rpm:.6f} inches/day)")
                print(f"  Multiplication ratio: {ratio:.6f}")

            # Determine if we should show detailed debug for this day
            debug_date_param = f"{this_day:%Y-%m-%d}" if (current_year == 2025 and this_day.month == 1 and pr_vals[day_cnt] > 0.0) else None

            # Rewrite with this year's day values (MIOMM temp + IOMM precip monthly)
            out_lines.extend(processing_data(
                chunk,
                tmax_vals[day_cnt], tmin_vals[day_cnt], pr_vals[day_cnt],
                rbm_mean_day=rbm, rpm_mean_day=rpm,
                timestamps=ts_24,
                enforce_wet_mask=True,
                debug_date=debug_date_param
            ))

        if PROGRESS_CB:
            try:
                PROGRESS_CB()
            except Exception:
                pass

    check_cancelled(cancel_event)

    # 3) Write the output (hourly lines only; no preamble; no year headers)
    output = Path(hcd_out_path)
    temporary_path = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=output.parent, suffix=".tmp", delete=False
        ) as fout:
            temporary_path = Path(fout.name)
            fout.write("\n".join(out_lines))
        check_cancelled(cancel_event)
        replace(temporary_path, output)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    
    # 4) Count precipitation days for comparison
    # Count baseline precip days
    baseline_wet_days = 0
    baseline_total_precip = 0.0
    for i in range(0, len(hourly_lines), 24):
        day_chunk = hourly_lines[i:i+24]
        day_precip = sum(
            float(ln.split(',')[HCD_PRECIPITATION_COL])
            for ln in day_chunk if ',' in ln
        )
        if day_precip > 0:
            baseline_wet_days += 1
            baseline_total_precip += day_precip
    
    # Count output precip days  
    output_wet_days = 0
    output_total_precip = 0.0
    for i in range(0, len(out_lines), 24):
        day_chunk = out_lines[i:i+24]
        day_precip = sum(
            float(ln.split(',')[HCD_PRECIPITATION_COL])
            for ln in day_chunk if ',' in ln
        )
        if day_precip > 0:
            output_wet_days += 1
            output_total_precip += day_precip
    
    print(f"\n=== PRECIPITATION SUMMARY ===")
    print(f"Baseline template: {baseline_wet_days} wet days, total precip = {baseline_total_precip:.2f} inches")
    print(f"Generated output:  {output_wet_days} wet days, total precip = {output_total_precip:.2f} inches")
    print(f"Wet days ratio: {output_wet_days}/{baseline_wet_days} = {output_wet_days/baseline_wet_days if baseline_wet_days > 0 else 0:.2%}")
