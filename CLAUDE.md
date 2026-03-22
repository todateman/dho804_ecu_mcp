# CLAUDE.md — DHO804 ECU タイミング測定スキル
# UNOR4_Chtbi-T_EFI 処理遅れ確認ガイド

このファイルは Claude Code が `dho804_ecu_mcp` MCP サーバーを使って
[UNOR4_Chtbi-T_EFI](https://github.com/todateman/UNOR4_Chtbi-T_EFI.git) の ECU 信号タイミングを測定・評価するための手順を定義する。

---

## MCP サーバー登録 (.mcp.json)

```json
{
  "mcpServers": {
    "dho804_ecu": {
      "command": "python",
      "args": ["-m", "dho804_ecu_mcp.server"],
      "env": {
        "DHO804_ADDRESS": "TCPIP::192.168.1.100::INSTR"
      }
    }
  }
}
```

DHO804 の IP アドレスは `Utility > Setup > LAN` で確認する。
USB接続の場合は `USB0::0x1AB1::0x0515::<シリアル番号>::INSTR` を使う。

---

## チャンネル配線

| CH  | 信号         | ピン | 論理   | 備考                              |
|-----|--------------|------|--------|-----------------------------------|
| CH1 | NE_Z_IN      | 9    | HIGH   | クランク 0° 基準 1pulse/rev **トリガ基準** |
| CH2 | G_IN         | 5    | LOW    | カムパルス 74HC14反転 2rev/pulse  |
| CH3 | INJ_OUT      | A0   | LOW=ON | 燃料噴射出力                      |
| CH4 | IGN_OUT      | A1   | LOW=ON | 点火出力                          |

**重要:** INJ/IGN は LOW=ON のため、パルス幅は `NWIDth`(負パルス幅) で測定される。

---

## ECU 動作条件

測定前に以下が満たされていることを確認する:
- `ENGOFF_IN` (pin 7) = **LOW** → `ENG_ON = true`
- `STR_IN` (pin 6) = **LOW** → スタートスイッチ ON
- エンジン回転中 (`tachoRpm > 0`)

---

## 処理フロー (ソースコード由来)

```
[ISR] NE_A_IN RISING → ReadNe_ISR()
  Ne_deg += 1
  NE_Z_IN=HIGH かつ Ne_deg>360 かつ G_Pulse_Flag
    → CycleReset = true  ← NE_Z_IN 立ち上がりで設定

[24μs 周期] Routine()  ← AGTimer.init(24, Routine)
  if CycleReset:
    cycleReset()         ← Ne_deg=0, INJ_His=false, IGN_His=false
    CycleReset = false
  
  if ENG_ON && INJ_Status==1 && !INJ_His:
    if Ne_deg >= INJ_STR_CA(=0):
      INJ_OUT = LOW  ← ★ NE_Z_IN↑ からの処理遅れ: 0〜24μs のはず

  if ENG_ON && IGN_Status==1 && !IGN_His:
    if Ne_deg >= (360 - calculatedIGN_CA):
      IGN_OUT = LOW  ← ★ MAPの進角角度に達したタイミングで発火
```

---

## 評価基準

| 測定項目                | 理論値/基準                      | OK 条件        |
|-------------------------|----------------------------------|----------------|
| NE_Z↑ → INJ↓ 処理遅れ  | 理論最大 24μs (ROUTINE_CYCLE_US) | < 72μs (3倍)  |
| NE_Z↑ → IGN↓ タイミング| MAP進角から計算した予測値        | 差 < 500μs    |
| INJ パルス幅             | INJ_time × 100μs                | 差 < 200μs    |
| IGN パルス幅             | IGNITION_HOLD_US = 5000μs       | 差 < 100μs    |
| 噴射→点火 順序           | INJ終了 → IGN開始 (正の値)      | > 0 ms         |
| NZ→INJ ジッタ (σ)       | < ROUTINE_CYCLE_US = 24μs       | σ < 24μs      |

---

## ツール一覧

### `dho804_connect`
DHO804 に VISA 接続する。最初に必ず呼び出す。
```
address: "TCPIP::192.168.1.100::INSTR"
```

### `dho804_setup_ecu`
ECU 測定用に全チャンネル・トリガ・統計を設定する。
```
timebase: "wide"   # 全体確認 (5ms/div)
           "zoom"  # 処理遅れ拡大 (20μs/div)
stat_count: 300    # 統計サンプル数
```

### `dho804_set_timebase`
タイムベースだけ切り替える (setup後に使用)。

### `dho804_collect`
統計サンプルを収集するために待機する。
```
wait_seconds: 8.0   # 3000rpm で約 300サンプル = ~6秒
reset_first: true
```

### `dho804_measure`
全測定項目の統計値を取得する。collect の後に呼ぶ。

### `dho804_evaluate`
測定値を ECU 理論値と比較して評価する。
`overall_status`: "OK" / "WARN" / "NG" / "NO_DATA"

### `dho804_run_full_measurement`
セットアップ→収集→測定→評価を一括実行するショートカット。

---

## 標準ワークフロー

### 基本計測 (最短手順)
```
1. dho804_connect        address="TCPIP::..."
2. dho804_run_full_measurement  wait_seconds=8, timebase="wide"
3. evaluation.overall_status を確認
```

### 処理遅れ詳細確認
```
1. dho804_connect
2. dho804_setup_ecu      timebase="wide", stat_count=300
3. dho804_collect        wait_seconds=8
4. dho804_evaluate       → overall_status, NE_Z↑→INJ↓ を確認
5. dho804_set_timebase   timebase="zoom"   ← 20μs/div に切り替え
6. dho804_collect        wait_seconds=5, reset_first=true
7. dho804_evaluate       → ジッタ(stddev)も確認
```

### 回転数別評価
エンジン回転数を変えながら dho804_run_full_measurement を繰り返し、
各回転数での処理遅れ・点火タイミング差を比較する。

---

## よくある問題と対処

| 症状 | 原因 | 対処 |
|------|------|------|
| NZ_to_INJ が負値 | CH1/CH3 の接続確認。INJ_OUT は LOW=ON なので RFDelay(↑→↓) | 配線確認 |
| NZ_to_INJ > 1ms | ISR と FreeRTOS の優先度競合 | AGTimer 優先度, vTaskSuspendAll 確認 |
| INJ_Width が MAP 理論値と大きく乖離 | calculatedINJ_time の更新タイミング | cycleReset 内の updateEngineMap() 確認 |
| IGN_Width ≠ 5000μs | IGNITION_HOLD_US または AGTimer 周期 | ROUTINE_CYCLE_US の実測確認 |
| 全項目 NO_DATA | ENG_ON=false | ENGOFF_IN(pin7)=LOW, STR_IN(pin6)=LOW を確認 |
| RPM=0 | NE_Z_IN 未接続またはトリガレベル不一致 | CH1 波形を zoom で確認、トリガレベル調整 |

---

## README 記載の既知課題

> 処理遅れに起因すると思われる過大な進角角度を設定している

`dho804_evaluate` の "NE_Z↑→IGN↓ 点火タイミング" の `diff` 値が
実際の進角補正量に相当する。この値を根拠に `ign_ca` の MAP 値を調整することで
進角精度が改善できる可能性がある。

---

## MCP サーバーのインストール

```bash
cd dho804_ecu_mcp
pip install -e .

# 動作確認
python -m dho804_ecu_mcp.server --help

# MCP Inspector でテスト
npx @modelcontextprotocol/inspector python -m dho804_ecu_mcp.server
```
