# KeepBreaker

生成 **Keep 可导入的跑步 FIT 记录**：400 m 操场绕圈、单次 25–30 分钟、里程略多于 3 km、最近 90 天内每天最多 1 份。自带图形界面、独立校验器和 Windows 便携版。

> **仅限个人学习研究，请勿商用或公开传播。** 生成记录可能违反 Keep 的服务条款，也可能被服务端识别；请自行评估风险，不要用于社交分享、排行榜、保险理赔、健康证明等场景。

![KeepBreaker GUI](docs/gui.png)

## 快速开始

### 方式一：便携版（推荐，不需要安装 Python）

1. 下载 [`dist/KeepBreaker-portable.zip`](dist/KeepBreaker-portable.zip)（约 16 MB）。
2. 解压到任意目录（路径可以含中文/空格）。
3. 双击 **`启动GUI.cmd`**。
4. 把“数量”改成 `1`、目录改成 `pilot`，先只生成 1 条试点导入 Keep 验证。
5. 试点正常后，数量改回 `30`、目录改回 `output`，批量生成。

便携版内置 Python 3.15 + Tk 9 运行时，支持 Windows 10/11 x64，不写注册表，整个文件夹可以放 U 盘带走。

### 方式二：源码运行

需要 Python 3.10+（含 tkinter，Windows 官方安装包默认包含）：

```powershell
# 双击，或：
python keep_fit_gui.py
```

没有图形界面需求时也可以直接用 CLI：

```powershell
.\run_gen.cmd --out output --count 30 --seed 20261203 --end-date 2026-12-02 --force
.\run_verify.cmd --samples samples --self-test --dir output
```

## 效果

生成记录导入 Keep 后的实际截图：

| 运动详情 | 记录列表 | 配速区间 |
|---|---|---|
| <img src="docs/keep-1.jpg" width="240"> | <img src="docs/keep-2.jpg" width="240"> | <img src="docs/keep-3.jpg" width="240"> |

详细参数、导入步骤、常见问题见 **[使用说明](使用说明.md)**。

## 功能

- **图形界面**：输出目录、数量、日期窗口、种子、时长/里程范围、排除日期、ZIP、自动校验、旧文件清理。
- **路线预览**：Canvas 直接绘制第一条记录的 GPS 轨迹，不依赖 Pillow。
- **独立校验器**：CRC、FIT 结构、时间/距离/分段/session/activity/manifest 一致性；不需要第三方 FIT 库。
- **可复现**：相同 seed + 相同日期窗口，生成的 FIT 逐字节一致。
- **便携化**：所有路径相对程序目录，设置保存在 `keepbreaker_settings.json`，不依赖注册表。
- **多线程**：生成/校验不卡界面，可停止；日志和进度实时显示。

## 本仓库能生成什么

默认参数：

| 项目 | 值 |
|---|---|
| 数量 | 30 条 |
| 日期 | 最近 90 天，每天最多 1 条 |
| 单次时长 | 25:00–29:50 |
| 单次里程 | 3.05–3.16 km |
| 配速 | 约 8:06–9:30 /km |
| 轨迹 | 大连理工大学开发区校区 400 m 操场，逆时针 |
| 分段 | 4 个（3 个 1 km + 尾段） |
| 轨迹点 | 260–305 个/条 |

`output/` 里已带一份生成结果（30 条，2026-09-04 ~ 2026-12-02，总计 93.02 km），可直接试用。

> 目前只内置大工开发区校区操场的轨迹模型。换到其他操场需要修改 `keep_fit_gen.py` 里的 `TRACK_*` 常量，并同步调整 `keep_fit_verify.py` 的轨迹范围。

## 目录结构

```text
.
├─ 启动GUI.cmd / 调试GUI.cmd     GUI 启动器
├─ keep_fit_gui.py                tkinter 界面
├─ keep_fit_gen.py                FIT 生成器
├─ keep_fit_verify.py             独立校验器
├─ run_gen.cmd / run_verify.cmd   CLI 启动器
├─ build_portable.cmd             构建便携版
├─ tools/make_portable.py         便携版构建脚本
├─ samples/                       3 份合成测试夹具（不含真实数据）
├─ output/                        示例输出（30 条 + zip + manifest + summary + 预览图）
├─ docs/                          GUI/Keep 效果图
├─ dist/KeepBreaker-portable.zip  便携版压缩包
├─ 使用说明.md                    完整使用说明
└─ README.md
```

## 参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `--out` | `output` | 输出目录 |
| `--count` | `30` | 生成数量 |
| `--seed` | `20261203` | 随机种子；相同 seed + 窗口可逐字节复现 |
| `--days` | `90` | 日期窗口天数 |
| `--start-date` / `--end-date` | 自动 | `YYYY-MM-DD`；默认终点为昨天 |
| `--exclude-dates` | 空 | 逗号分隔的日期，用于避开真实记录 |
| `--min-duration` / `--max-duration` | `1500` / `1790` | 单次时长（秒） |
| `--min-distance-m` / `--max-distance-m` | `3050` / `3160` | 单次里程（米） |
| `--force` | 关 | 覆盖同名文件 |
| `--dry-run` | 关 | 只打印计划，不写文件 |
| `--no-zip` | 关 | 不生成 ZIP |
| `--with-stop-event` | 关 | 补 timer stop 事件（严格导入器兼容） |
| `--with-file-creator` | 关 | 补 file_creator 消息 |
| `--manufacturer` / `--product` | `255` / `65535` | 厂商/产品 ID，默认与样例一致 |

## 校验

```powershell
.\run_verify.cmd --samples samples --self-test --dir output
```

`samples/` 是 3 份**合成夹具**，用于验证解析器和 CRC；仓库不包含真实 Keep 导出、分享网页或账号信息。

当前输出：

```text
PASS
  files: 30
  dates: 2026-09-04 .. 2026-12-02 (30 unique)
  duration: 1501..1763 s (avg 1641 s)
  distance: 3050..3151 m (avg 3101 m)
  records/file: 260..305
  total: 93.02 km, 13h40m
```

## 导入 Keep

先只导入 1 条试点，确认 Keep 接受后再批量导入。推荐试点：

```text
output/activity_20260904_174002.fit
2026-09-04 17:40:02，28:21，3.13 km
```

导入后核对日期、时长、里程、轨迹、分段和来源设备。若被拒，可尝试 GUI“高级”里的 `timer stop` / `file_creator`、换厂商/产品 ID，或使用佳速通（GarSync）的 FIT 导入/修补功能。详见 [使用说明](使用说明.md)。

## 开发与测试

```powershell
# GUI 无窗口自检
python keep_fit_gui.py --self-check

# 校验器自检
python keep_fit_verify.py --samples samples --self-test

# 重新构建便携版（需要本机 Python + tkinter）
.\build_portable.cmd
```

FIT 编码为小端，协议 `0x20`，profile `21188`，CRC-16/ARC；时间基准 `1989-12-31T00:00:00Z`，文件名使用 UTC+8 本地时间。首条 record 与 Keep 导出一致，只写 `timestamp/lat/lon/altitude/distance`（无速度/步频），随后重新定义完整 record。

## 隐私

- 仓库不包含真实 Keep 分享网页（原网页 URL 中带 `_uid` / `shareid`）、真实账号信息或真实运动数据。
- `samples/` 是合成测试夹具；`output/`、`docs/` 中的记录和截图不含账号名、手机号或邮箱。
- 生成数据是虚构的；但导入 Keep 后会进入你的账号，请不要把带账号信息的截图或 FIT 发到公开 Issue。

## 免责声明

本项目仅用于学习 FIT 文件格式、运动数据生成与桌面 GUI 开发。使用者应自行确认导入行为是否符合目标软件的服务条款和当地法律。作者不对因使用本工具产生的账号风险、数据问题或其它后果负责。

如果这个项目对你有帮助，欢迎点一颗 Star：

<https://github.com/exis-tion/SLKeepBreaker>
