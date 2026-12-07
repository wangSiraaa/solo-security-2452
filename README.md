# 钟琴外借音色与校音工作台

纯 Python 标准库实现（无 numpy/scipy），离线运行。回答的问题：

> 乐器厂外借半套钟琴音色后，学员自己的两根琴条能否据此调成同一组和弦？

结论：**可以，但只在授权音域内**。本仓库把“授权边界、不可区分外借、
两路外发方案、拍频调律判断、撤权与换样本的局部影响”全部做成可执行、
可哈希复核的代码与测试。

## 目录

```
glock/
  tuning.py      音律数学：等分/纯律/中庸全音律，参考音可现场重定
  dsp.py         零依赖 FFT/Goertzel/谱峰/双段衰减拟合/重采样/WAV 读写
  synth.py       琴条加性合成：分键区、4 力度层交叠、音分微调、双段衰减、释放尾音
  bank.py        工厂母库 + 授权清单（留厂资产与外借白名单的唯一边界）
  exporter.py    外借导出程序：路线 A（可重排公开库）/ 路线 B（限域连续片段）
  chords.py      获准音域内的和弦枚举
  analysis.py    两根琴条录音分析（基音、泛音列、衰减）
  workbench.py   拍频判断、重调决策、练习伴奏合成
  reader.py      普通 WAV 读器：单音频差/衰减对比 + 合响数拍
  delegation.py  音色授权岗：代签范围、依赖账、提交逐次确认、回查口
  cli.py         命令行入口
tests/           30 个 unittest（含一条完整端到端叙事）
baseline_checks/ 早版工作树基线（旧导出金色哈希 + 撤层 / 授权检查）
```

## 音色授权岗（代签范围与依赖账）

`delegation.py` 把“接力编课”的授权链做成可哈希复核的模型：

- **委托 `Delegation`**：本馆（原出借许可持有人）出给代签老师的临时代签权，
  绑定 `representees`（可代表的编课人）、`lessons`、力度范围 / 显式层白名单。
  一次性委托签一次即用尽。
- **不能顺手转给接班人**：代签人必须等于委托 `delegate` 且当前 `on_duty`；
  换班人未经本馆重新出委托一律 `pending_redelegation`。
- **材料边界看实际交付**：`MaterialCatalog` 同时校验工厂放行表、本次许可、
  委托力度范围与撤层记录。同一来源里“已放行键层”也可能因本次许可或委托
  范围而不进这次借用。
- **依赖账**：`ingest_export` 吃进路线 A 清单，登记层片段与过渡片段的来源
  哈希与 `derived_from` 派生来路。
- **撤层可核依据**：`withdraw_layer` 给出受影响的片段 / 签署，区分撤层前已
  确认（追认合法）与未确认（须重新委托）。
- **提交时逐次确认**（本方案的“实现一路”）：先 `issue` 再在 `confirm` 时
  以实际委托为准确认；撤回后、离岗后、撤层后的签署都会被挂起。
- **回查口**：`recheck` 重算证词并核对磁盘上的实发片段哈希，篡改即报。
- **身份进证词**：证词里含代签人、被代表者、课号、**当班资格**与片段来源
  哈希——“获准委托换一层”或“同样来路换值班资格”都会产出不同的真实课件。
- **编课人入口 `LessonAuthorEntry`**：掌当班身份、各课允许变更与已上交锁定
  内容；`submit` 消费授权完成实际签署，`arrangements(lesson)` 让下一端按课号
  取到 `usable` / `suspended`，并区分 `pending_redelegation` 与
  `lesson_not_changeable`。

早版母库/导出逻辑未被改动：`baseline_checks/old_export_regression.py` 对照
从 `glock-v1-early` 工作树生成的金色哈希，逐条相同。

## 授权模型如何落地

- 母库 `body/<键>/<力度层>.wav` 与 `tail/<键>.wav` 只存在于工厂侧；
  元数据里的 `released_notes` / `released_tails` 是工厂单方持有的放行表。
- `License` 只描述申请范围；`open_loaned_materials` 同时校验申请与放行表，
  索要保留音或留厂尾音一律 `PermissionError`，原采样与释放尾音不会随意外发。
- 导出只读取 `LoanedMaterial` 中已授权的字节，产物带 SHA-256 清单。
- **两份只在保留音上不同的母库，导出的外借包哈希完全一致**
  （`tests/test_export.py::test_01`）——下家无法区分。

## 两路外发方案（任选其一，都支持事后选和弦）

| | 路线 A 公开可重排库 | 路线 B 合约连续响应片段 |
|---|---|---|
| 产物 | SFZ + 每层 WAV + 重制的力度交叠过渡 | 五档力度网格的预渲染片段 |
| 音高变化 | 映射层 tune，不发原采样 | 限域内重采样移频，超域拒绝并提示回厂 |
| 尾音 | 不含（留厂），用本地短 WAV 重制余韵 | 不含 |
| 撤一层边界授权 | 该层与相邻过渡移除/换材料，其它键不变 | 缺层自动退到最近授权层 |

两路的清单都带 `chords.selectable`：只列出组成音全部授权的和弦。

## 校音工作台

1. 校音员拿到外借件后才提供参考音（如 A=219.5Hz）与非等分律目标
   （纯律/中庸全音律/自定义 12 音分表）。
2. 分析两根独立录音 WAV：谐波支持度评分估基音（对敲击噪声稳健，
   实测误差 ≤3 音分），谱峰归入泛音序号，拟合双段衰减。
3. 按和弦所含音程（3:2、5:4、6:5…）只取相关的重合泛音对，数当前拍频，
   再在 ±40 音分网格上搜索让拍频失配最小的微调量，给出
   “哪根须重调、调多少音分、能否维持目标拍频”。
4. 用本地合成器渲染可听练习伴奏 WAV；普通读器可独立复核频差、衰减与拍频。

### 换第二泛音样本的局部性

`tests/test_workbench.py::test_06` 与端到端测试验证：把 B 换成
“基音相同、第二泛音偏移约 50 音分”的样本后，只有真正使用第二泛音
重合的和弦（maj/min）调律判断改变；aug/dim 的判断逐位不变。

## 运行

```bash
python3 -m unittest discover -s tests -v     # 19 个测试，约 1 分钟

PYTHONPATH=. python3 -m glock.cli build-bank factory --variant A --retained 76,79
PYTHONPATH=. python3 -m glock.cli make-license license.json \
    --notes "60:0,1,2,3;62:0,1,2,3;64:0,1,2;65:0,1,2,3;67:0,1,2,3"
PYTHONPATH=. python3 -m glock.cli export factory license.json loan
PYTHONPATH=. python3 -m glock.cli workbench barA.wav barB.wav temp.json chords.json wb_out
PYTHONPATH=. python3 -m glock.cli reader barA.wav barB.wav
PYTHONPATH=. python3 -m glock.cli retune segment.wav out.wav 25 --max-shift 50
```

## 设计取舍

- FFT 用手写基 2 Cooley–Tukey，频谱读数零填充到 131072 点提高频率精度；
  采样率 32kHz、16-bit PCM，任何普通 WAV 读器都能打开。
- 拍频重合对要求“第 ra 号泛音 对 第 rb 号泛音”精确成员，不做整除放宽，
  否则同音比 (1,1) 会让无关泛音污染所有和弦的判断。
- 纯解释器性能下逐泛音带通衰减过贵，泛音 tau 采用整信号长段时间常数
  （代码注释中已如实说明）。
