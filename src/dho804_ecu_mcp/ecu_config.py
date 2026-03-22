"""
ECU定数・MAPテーブル
UNOR4_Chtbi-T_EFI ソースコード (main.cpp) より抜粋
"""
from dataclasses import dataclass
from typing import Optional

# ── ソースコード由来の定数 ────────────────────────────────
ROUTINE_CYCLE_US: int  = 24      # AGTimer周期 [μs]
IGNITION_HOLD_US: int  = 5000   # IGNITION_HOLD_US [μs]
INJ_STR_CA: int        = 0      # 噴射開始角度 [deg] (現状固定)
TACHO_RPM_MAX: int     = 6000   # 上限 RPM

# ── ピン割り当て (参照用) ─────────────────────────────────
PINS = {
    "NE_A_IN":     2,   # クランクAパルス (1°/pulse, 割り込み)
    "NE_B_IN":     8,   # クランクBパルス (位相)
    "NE_Z_IN":     9,   # クランク0°基準 (1pulse/rev)  ← CH1
    "WH_IN":       3,   # 車軸パルス
    "G_IN":        5,   # カムパルス (2rev/pulse)       ← CH2
    "STR_IN":      6,   # スタートスイッチ
    "ENGOFF_IN":   7,   # キルスイッチ
    "INJ_OUT":    "A0", # 燃料噴射 LOW=ON              ← CH3
    "IGN_OUT":    "A1", # 点火      LOW=ON              ← CH4
    "STR_OUT":    "A2",
    "DISRESET_OUT":"A3",
    "MA735_CS":    10,
}

# ── DHO804 チャンネル割り当て ──────────────────────────────
CHANNEL_MAP = {
    "CH1": {"signal": "NE_Z_IN",  "pin": 9,   "active": "HIGH", "note": "クランク0°基準 1pulse/rev トリガ基準"},
    "CH2": {"signal": "G_IN",     "pin": 5,   "active": "LOW",  "note": "カムパルス 74HC14反転入力 2rev/pulse"},
    "CH3": {"signal": "INJ_OUT",  "pin": "A0","active": "LOW",  "note": "燃料噴射出力 LOW=ON"},
    "CH4": {"signal": "IGN_OUT",  "pin": "A1","active": "LOW",  "note": "点火出力 LOW=ON"},
}

# ── デフォルトMAPテーブル ─────────────────────────────────
@dataclass
class MapEntry:
    rpm:      int    # rpm上限
    inj_time: int    # 噴射時間 (×0.1ms)
    ign_ca:   int    # 点火進角 [deg]

DEFAULT_MAP: list[MapEntry] = [
    MapEntry(400,  90, 115),
    MapEntry(800,  90, 115),
    MapEntry(1200, 90, 115),
    MapEntry(1600, 90, 120),
    MapEntry(2000, 90, 120),
    MapEntry(2400, 85, 140),
    MapEntry(2800, 85, 140),
    MapEntry(3200, 75, 150),
    MapEntry(3600, 72, 170),
    MapEntry(4000, 68, 175),
    MapEntry(4400, 65, 185),
    MapEntry(4800, 63, 185),
    MapEntry(5200, 57, 185),
    MapEntry(5600, 57, 185),
    MapEntry(6000, 57, 185),
]

def lookup_map(rpm: float) -> Optional[MapEntry]:
    """回転数からMAPエントリを返す (ソースの lookup ロジックを再現)"""
    for entry in DEFAULT_MAP:
        if rpm < entry.rpm:
            return entry
    return None

def expected_inj_us(rpm: float) -> Optional[float]:
    """MAP由来の予測噴射時間 [μs]"""
    e = lookup_map(rpm)
    return e.inj_time * 100.0 if e else None

def expected_ign_delay_s(rpm: float) -> Optional[float]:
    """NE_Z↑ から 点火発火まで の予測時間 [s]
    発火角 = 360 - ign_ca  →  時間 = (発火角/360) × 周期
    """
    e = lookup_map(rpm)
    if e is None:
        return None
    crank_period_s = 60.0 / rpm
    fire_angle = 360 - e.ign_ca   # NE_Z(0°)から数えた発火クランク角
    return (fire_angle / 360.0) * crank_period_s

# ── 評価しきい値 ──────────────────────────────────────────
class Thresholds:
    # NE_Z↑→INJ↓ 処理遅れ上限 [μs]  理論max=24μs, 余裕3倍
    NZ_INJ_DELAY_OK_US: float  = ROUTINE_CYCLE_US * 3    # 72 μs
    NZ_INJ_DELAY_WARN_US: float = ROUTINE_CYCLE_US * 10  # 240 μs

    # IGNタイミング vs MAP予測 許容誤差 [μs]
    IGN_TIMING_OK_US: float    = 500.0
    IGN_TIMING_WARN_US: float  = 2000.0

    # INJ幅 vs MAP理論値 許容誤差 [μs]
    INJ_WIDTH_OK_US: float     = 200.0

    # IGN幅 vs IGNITION_HOLD_US 許容誤差 [μs]
    IGN_WIDTH_OK_US: float     = 100.0
