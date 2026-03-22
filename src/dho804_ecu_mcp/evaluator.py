"""
ECU処理遅れ評価ロジック
測定値 vs ECUソースコード由来の理論値を比較
"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Optional
from .oscilloscope import StatRow
from .ecu_config import (
    ROUTINE_CYCLE_US, IGNITION_HOLD_US,
    Thresholds, expected_inj_us, expected_ign_delay_s, lookup_map
)


@dataclass
class CheckResult:
    name:     str
    status:   str          # "OK" | "WARN" | "NG" | "NO_DATA"
    actual:   Optional[float]   # [同一単位]
    expected: Optional[float]
    diff:     Optional[float]
    unit:     str
    message:  str

    def to_dict(self) -> dict:
        return {
            "name":     self.name,
            "status":   self.status,
            "actual":   self.actual,
            "expected": self.expected,
            "diff":     self.diff,
            "unit":     self.unit,
            "message":  self.message,
        }


@dataclass
class EvaluationResult:
    rpm:              float
    crank_period_ms:  Optional[float]
    map_entry:        Optional[dict]
    checks:           list[CheckResult] = field(default_factory=list)
    summary:          str = ""

    def overall_status(self) -> str:
        statuses = {c.status for c in self.checks}
        if "NG" in statuses:
            return "NG"
        if "WARN" in statuses:
            return "WARN"
        if "NO_DATA" in statuses:
            return "NO_DATA"
        return "OK"

    def to_dict(self) -> dict:
        return {
            "rpm":             self.rpm,
            "crank_period_ms": self.crank_period_ms,
            "map_entry":       self.map_entry,
            "overall_status":  self.overall_status(),
            "checks":          [c.to_dict() for c in self.checks],
            "summary":         self.summary,
        }


def evaluate(rows: list[StatRow]) -> EvaluationResult:
    """測定統計値リストから評価結果を生成"""

    # ── 回転数取得 ──────────────────────────────────────
    row_map = {r.label: r for r in rows}

    crank_period = _avg(row_map.get("Crank_Period"))
    rpm = (60.0 / crank_period) if (crank_period and crank_period > 0) else 0.0
    crank_period_ms = crank_period * 1000.0 if crank_period else None

    me = lookup_map(rpm) if rpm > 0 else None
    map_entry = {"rpm_range_upper": me.rpm,
                 "inj_time_x01ms": me.inj_time,
                 "ign_ca_deg": me.ign_ca} if me else None

    result = EvaluationResult(
        rpm=rpm,
        crank_period_ms=crank_period_ms,
        map_entry=map_entry,
    )

    # ── Check 1: NE_Z↑→INJ↓ 処理遅れ ─────────────────
    nz_inj = _avg(row_map.get("NZ_to_INJ"))
    if nz_inj is not None:
        us = nz_inj * 1e6
        exp_us = float(ROUTINE_CYCLE_US)
        diff_us = us - exp_us
        if us <= 0:
            st, msg = "WARN", f"負値({us:.1f}μs): トリガエッジ確認 / チャンネル反転の可能性"
        elif us < Thresholds.NZ_INJ_DELAY_OK_US:
            st, msg = "OK",   f"正常 ({us:.1f}μs < {Thresholds.NZ_INJ_DELAY_OK_US:.0f}μs)"
        elif us < Thresholds.NZ_INJ_DELAY_WARN_US:
            st, msg = "WARN", f"遅延やや大 ({us:.1f}μs) — FreeRTOS割り込み競合を確認"
        else:
            st, msg = "NG",   f"遅延大 ({us:.1f}μs) — AGTimer/ISR競合またはNE_Z接続確認"
        result.checks.append(CheckResult(
            "NE_Z↑→INJ↓ 処理遅れ", st, us, exp_us, diff_us, "μs", msg
        ))
    else:
        result.checks.append(_no_data("NE_Z↑→INJ↓ 処理遅れ", "μs",
            "信号が検出されていません。ENG_ON=true(ENGOFF_IN=LOW)か確認"))

    # ── Check 2: NE_Z↑→IGN↓ 点火タイミング vs MAP予測 ─
    nz_ign = _avg(row_map.get("NZ_to_IGN"))
    exp_ign_s = expected_ign_delay_s(rpm) if rpm > 0 else None
    if nz_ign is not None and exp_ign_s is not None:
        us = nz_ign * 1e6
        exp_us = exp_ign_s * 1e6
        diff_us = us - exp_us
        if abs(diff_us) < Thresholds.IGN_TIMING_OK_US:
            st, msg = "OK",   f"MAP予測と一致 (差={diff_us:+.0f}μs)"
        elif abs(diff_us) < Thresholds.IGN_TIMING_WARN_US:
            st, msg = "WARN", f"MAP予測と差あり (差={diff_us:+.0f}μs) — 進角補正値を確認"
        else:
            st, msg = "NG",   f"MAP予測と大きくズレ (差={diff_us:+.0f}μs) — 点火ロジック要確認"
        result.checks.append(CheckResult(
            "NE_Z↑→IGN↓ 点火タイミング", st, us, exp_us, diff_us, "μs", msg
        ))
    elif nz_ign is None:
        result.checks.append(_no_data("NE_Z↑→IGN↓ 点火タイミング", "μs",
            "点火信号が検出されていません。ENG_ON=true か確認"))
    else:
        result.checks.append(_no_data("NE_Z↑→IGN↓ 点火タイミング", "μs",
            "回転数が取得できていません"))

    # ── Check 3: INJ幅 vs MAP理論値 ───────────────────
    inj_w = _avg(row_map.get("INJ_Width"))
    exp_inj_us = expected_inj_us(rpm) if rpm > 0 else None
    if inj_w is not None and exp_inj_us is not None:
        us = inj_w * 1e6
        diff_us = us - exp_inj_us
        ok = abs(diff_us) < Thresholds.INJ_WIDTH_OK_US
        result.checks.append(CheckResult(
            "INJ幅 vs MAP理論値", "OK" if ok else "WARN",
            us, exp_inj_us, diff_us, "μs",
            f"実測={us:.0f}μs 理論={exp_inj_us:.0f}μs 差={diff_us:+.0f}μs" +
            ("" if ok else " — INJ_timeパラメータ確認")
        ))
    elif inj_w is None:
        result.checks.append(_no_data("INJ幅 vs MAP理論値", "μs",
            "INJ信号が検出されていません (LOW=ON側を確認)"))
    else:
        result.checks.append(_no_data("INJ幅 vs MAP理論値", "μs", "回転数取得不可"))

    # ── Check 4: IGN幅 vs IGNITION_HOLD_US ────────────
    ign_w = _avg(row_map.get("IGN_Width"))
    if ign_w is not None:
        us = ign_w * 1e6
        diff = us - IGNITION_HOLD_US
        ok = abs(diff) < Thresholds.IGN_WIDTH_OK_US
        result.checks.append(CheckResult(
            "IGN幅 vs IGNITION_HOLD_US", "OK" if ok else "WARN",
            us, float(IGNITION_HOLD_US), diff, "μs",
            f"実測={us:.0f}μs 理論={IGNITION_HOLD_US}μs 差={diff:+.0f}μs" +
            ("" if ok else " — IGNITION_HOLD_US定数またはAGTimer周期を確認")
        ))
    else:
        result.checks.append(_no_data("IGN幅 vs IGNITION_HOLD_US", "μs",
            "IGN信号が検出されていません"))

    # ── Check 5: 噴射→点火 順序 ───────────────────────
    seq = _avg(row_map.get("INJ_end_to_IGN"))
    if seq is not None:
        ms = seq * 1000.0
        if seq > 0:
            result.checks.append(CheckResult(
                "噴射終了→点火 順序", "OK", ms, None, None, "ms",
                f"正常順序: 噴射終了から点火まで +{ms:.2f}ms"
            ))
        else:
            result.checks.append(CheckResult(
                "噴射終了→点火 順序", "NG", ms, None, None, "ms",
                f"異常: 点火が噴射より先 ({ms:.2f}ms) — EFIロジック要確認"
            ))
    else:
        result.checks.append(_no_data("噴射終了→点火 順序", "ms",
            "INJまたはIGN信号が検出されていません"))

    # ── Check 6: ジッタ評価 ────────────────────────────
    nz_inj_row = row_map.get("NZ_to_INJ")
    if nz_inj_row and nz_inj_row.stddev is not None:
        jit_us = nz_inj_row.stddev * 1e6
        ok = jit_us < ROUTINE_CYCLE_US
        result.checks.append(CheckResult(
            "NZ→INJ ジッタ (stddev)", "OK" if ok else "WARN",
            jit_us, float(ROUTINE_CYCLE_US), None, "μs",
            f"σ={jit_us:.1f}μs" +
            ("" if ok else " — ISRとRoutine()の競合またはFreeRTOSスケジューラを確認")
        ))

    # ── サマリー生成 ───────────────────────────────────
    ov = result.overall_status()
    ng_checks  = [c for c in result.checks if c.status == "NG"]
    warn_checks = [c for c in result.checks if c.status == "WARN"]
    result.summary = _make_summary(rpm, ov, ng_checks, warn_checks)

    return result


def _avg(row: Optional[StatRow]) -> Optional[float]:
    return row.avg if row else None


def _no_data(name: str, unit: str, hint: str) -> CheckResult:
    return CheckResult(name, "NO_DATA", None, None, None, unit, hint)


def _make_summary(rpm: float, status: str, ng: list, warn: list) -> str:
    lines = [f"回転数: {rpm:.0f} rpm  総合評価: {status}"]
    if ng:
        lines.append("【NG】" + " / ".join(c.name for c in ng))
    if warn:
        lines.append("【WARN】" + " / ".join(c.name for c in warn))
    if status == "OK":
        lines.append("全チェック正常。処理遅れは仕様範囲内です。")
    if rpm == 0:
        lines.append("⚠ 回転数=0: エンジン稼働中(ENG_ON=true)か確認してください")
    return "  ".join(lines)
