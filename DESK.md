# 验图台（image_desk）：只交出看不见其余像素的画稿

在 `anon_station` 匿名上传柜之上构建的“验图台”子系统。教学图是一张
**96×64 的合成小画稿**（纯标准库生成、编码为真实 PNG，可用任意看图工具/
ImageMagick 打开），切成 **4 个 48×32 图版段**，每段作为一个带自描述帧头
（`TILEF1`：作品号、段号、版本、精确矩形、RGB 像素）的 base64 字符串，
**通过 `anon_station` 的真实 CLI 子进程分段交付**（HMAC 见证、领位条、
换线迁移、幂等写段、最终签收一应俱全）。

- 一键端到端情景（58 项断言）：`python3 desk_demo.py`（或 `./desk.sh`）
- 单元/集成测试（26 项）：`python3 -m unittest tests.test_image_desk -v`
- 附带演练（可单独运行）：
  - `python3 baseline_checks/desk_git_compare.py` — Git 对照树与变更范围
  - `python3 baseline_checks/desk_confidentiality_control.py` — 替换未公开像素对照
- 独立复核命令（评选侧视角，全新进程）：
  - `python3 -m image_desk png-info --file desk-run/carriers/public-hang/publish.png`
  - `python3 -m image_desk verify-bundle --bundle desk-run/carriers/external-machine --offline`
  - `python3 -m image_desk assemble-tree --archive desk-run/git-archive --ref compare/segment-replace`

仅依赖 Python 3 标准库与系统 `git`；`convert`/`file` 仅用于额外的“真实
打开”旁证，缺失时自动跳过，不影响断言。

## 题目要求 → 实现与证据对照

| 题目要点 | 实现 | 运行后证据 |
| --- | --- | --- |
| 教学图可能由匿名柜不同线路先后交来；照附带演练确认接续是同一件完整图而非两次投稿 | `desk_demo.py` 步骤 1 复刻 `baseline_checks/transfer.py`：seg0/1 走 `gallery-line-A`，新线 `gallery-line-B` 未迁移被拒（退出码 7），持原领位条 `migrate` 后续 seg2/3，同一 `rid` 签收；帧头校验四段同作品、序号 0–3、矩形合布局 | 日志“通道接续记录可见 A→B”；`desk-run/reports/scenario-report.json` → `cabinet`、`checks` |
| 用 Git 从原始提交分出对照树 | `image_desk/gitarchive.py`：`desk-run/git-archive` 中 `main` 为原始归档提交；`git branch compare/segment-replace main` 并 `git worktree add desk-run/git-compare` 挂出独立对照工作树 | 报告 `git.main_sha/compare_sha/ancestor=true`；`reports/git-log-graph.txt` |
| 柜侧从真实分段组装，识别获准图版、矩形、变更范围，查清预览取自哪次真实归档 | 柜侧解析交付件 `segments` → `assemble_frames` 重组 PNG；审批绑定 `plate_id + git commit + delivery rid`；换版只改 `tiles/tile-3.frame.b64`，变更记录 `changes/CHG-TILE3-R2.json` 把段号映射到矩形 `(48,32,48,32)`，像素差 681 个全在矩形内、矩形外 0 | `git.diff_stat`、`change_range`；每张回执 `provenance` 含 commit/rid/段号；`assemble-tree` CLI 可从任意 ref 重组 |
| 画室只批准公开某一块 | 唯一公开矩形 `R-PUBLIC-CORNER = (0,0,48,32)`（左上象限，画有太阳山丘与 `PUB-1` 蓝框）；审批批次 `APB-TEACH01-PUBLIC-01` + 许可 `LIC-PUBLIC-V1` 只授权该矩形 | 批次/许可 HMAC 签名；`authorize_export` 强制 purpose/profile/rect/carrier 四项 |
| 评选方只能从确实交齐的图工作，只能接到获准导出物 | 评选侧 `image_desk/selection.py` 只从完整组装图或 R0 像素包取像素；`verify_carrier_bundle` 从磁盘独立核验批次签名、许可范围、清单哈希、回单签名、墙色彩尺寸、PNG 哈希绑定（10–11 项检查） | 三个载体 `verdicts.*.ok=true`；CLI 退出码 0 |
| 输出可实际打开的发布图和收件回单 | 自带 PNG 编码器产出标准 8-bit RGB PNG（`file` 识别、ImageMagick 解出 P6）；每张导出有 HMAC 密封 `receipt.json`（回执号、时间、批次/许可/图版/提交、矩形/profile、PNG 与解码像素双哈希、墙检结果），并追加 `selection/receipts.jsonl` 台账 | `carriers/public-hang/publish.png`（144×96）+ `receipt.json`；`verify-verdict.json` |
| 未授权区域始终不可从任何输出读回 | 公开渲染只有一条受监护路径 `render_rect_png(source, R0, profile)`：先几何裁剪 R0 再缩放编码；另提供只含 R0 像素的 `PACK-R0-01.pack.json`；审计做字节对照 + 解码后机密标记色扫描 | 见下节；所有公开导出 SHA 同为 `79b66da4…`，标记色计数 0 |
| 正例：交一角给展墙 | 步骤 3 预生成 48/144/240 三档合格图，144×96 作为原公示上墙图封入 `CAR-PUBLIC-HANG-01` 载体并取得回执 | `carriers/public-hang/` |
| 从原入口把一个交付段换成另版；保留原图；换仅供内览的评选授权 | 先演示原柜单签收后原位覆盖被 `CONFLICT` 拒绝（归档不可静默改）；换版段 `tile3@v2` 走真实修订单 `RSV-…`（柜单 2）归档，在对照树提交；`main` 原 v1 原样保留；另发 `APB-TEACH01-REVIEW-V2` + `LIC-REVIEW-V2`（purpose 仅 `internal-review`、矩形为全图、载体仅 `internal-vault`），在隔离金库渲染 v2 全图（含 V2 青色棋盘、无 V1 洋红条） | 步骤 4/6；`carriers/internal-vault/`；越权用例 `PURPOSE_NOT_AUTHORIZED` |
| 用替换未公开像素的对照确定字节/解码仍满足保密 | 三组实验（见下），报告 `audit/confidentiality-control.json` | `audit/confidentiality-control.json` |
| 最后一小时：内展墙临时新尺寸；外展机断网持旧许可；原公示不可取消 | 步骤 7 完整演练并给出处置决策 | `last-hour/`、报告 `decisions` 与 `disposition` |
| 可预生成合格图，也可把批准像素带到评选处按需渲染；任选并决定兑现时机/重交凭据/旧衍生可用性 | 采用**混合方案**（见“最后一小时决策”），两条路径都有可运行实现与断言 | `profiles/`（选项 A）+ `packs/R-PUBLIC-CORNER.pack.json` 与 300×200 按需渲染（选项 B） |

## 合成画稿与分段布局

```
+---------------------------+---------------------------+
| tile0 R-PUBLIC-CORNER     | tile1 机密 KEY-A          |
| (0,0,48,32) 公开一角       | (48,0,48,32) 绯红棋盘     |
| 太阳/山丘/PUB-1/蓝审批框    |                           |
+---------------------------+---------------------------+
| tile2 机密 SEC-2 条形码    | tile3 机密 V1 洋红横条    |
| (0,32,48,32)              | (48,32,48,32) → V2 青棋盘 |
+---------------------------+---------------------------+
```

v1 与 v2 只有 tile3 不同（681 个像素变化，全部落在 `(48,32,48,32)`）。
公开角与变更范围在几何上互不相交，这是“换版不影响已公开一角”的物理基础；
但保密结论不依赖布局巧合，而由下面的替换对照独立证明。

## 保密替换对照（核心证据）

`image_desk/pixels.py::run_replacement_control` 对同一导出管线分别渲染
`base` 与“替换了未公开像素的变体”，比较**编码字节**与**解码像素**：

- **E1 换版对照**：v1 全图 vs v2 全图（tile3 被另版替换）→ 公开角 144×96
  导出字节相同、解码像素相同。
- **E2 像素替换对照**：v1 vs 把 R0 之外所有像素替换为确定性 xorshift 噪声场
  → 公开导出仍逐字节相同。
- **E3 反向牙（泄漏对照）**：故意用错误导出器把**整张 96×64** 缩放到同样
  144×96（与公开角同为 3:2，尺寸伪装性强）→ 替换对照立即检出字节/解码差异。
  这证明对照实验真的有能力发现泄漏，而不是恒真的仪式。
- **真实归档闭环**：从 Git 对照分支提交里重组 v2 树，重新裁剪 R0 导出，
  其 SHA-256 与实际上墙的 `publish.png`、E2 对照导出**三者完全相同**
  （本次运行前缀 `79b66da4a419…`，且跨进程/跨运行稳定）。
- **解码内容扫描**：所有公开 PNG（144×96 与临时 300×200）解码后，
  机密图版专用标记色（洋红 `(255,0,255)`、青 `(0,255,255)`、绯红
  `(200,0,80)` 等）出现次数为 0；发布图像素与“仅 R0 裁剪 + 规定重采样”
  的期望结果逐像素相等。

结论：交出物的字节与解码内容都不包含、也不依赖任何未公开像素；即使把
未公开像素换成任意内容，公开导出不变。

## 信任模型与凭据链（本地模拟）

- `anon_station/cabinet/gateway.key`：通道见证、领位条/凭单 HMAC（原有设施）。
- `desk-run/authority/approval.key`：**画室审批权威**，签发审批批次、许可、
  展墙设备凭证（HMAC-SHA256，JWT 风格 token；外层文档 id 与签名声明绑定，
  篡改 token 或外层 id 都会被拒）。
- `desk-run/selection/selection.key`：**评选侧**，独立签发收件回单与一次性
  render grant，并密封载体清单。
- 离线外展机的载体 `carriers/external-machine/trust/` 内携带两把验证密钥
  （模拟断网机器预装的信任材料；`verify-bundle --offline` 只用包内材料）。
  真实部署应换成非对称签名：权威/评选侧持私钥，展墙只持公钥。

许可四要素授权（`authorize_export`）：`purpose`（public-wall /
internal-wall / internal-review）、`profile`（尺寸+重采样目录）、
`rect`（必须被许可矩形包含）、`carrier`（signed-bundle /
offline-machine / internal-vault）。任何一项不匹配都给出稳定错误码
（`PURPOSE_NOT_AUTHORIZED`、`PROFILE_NOT_IN_LICENSE`、
`RECT_NOT_APPROVED`、`CARRIER_NOT_ALLOWED`）。

## 最后一小时的决策（可在 `reports/scenario-report.json -> decisions` 复核）

1. **内展墙新尺寸 300×200（双线性）——当场兑现（选项 B 按需渲染）。**
   该尺寸在审批包络（≤512×512、rgb8、sRGB、3:2）与
   `LIC-INTERNAL-WALL-V1` 的 profile 清单内，因此**不需要画室重新审批**；
   但内展墙必须**重交设备凭证 `WALL-INTERNAL` + 尺寸请求**，评选侧核验后
   用评选密钥签发**一次性 render grant**（绑定像素包哈希、尺寸、墙；
   第二次使用报 `RENDER_GRANT_ALREADY_USED`），随后由合格设备从
   `PACK-R0-01`（只含 R0 像素）渲染，回执 `RCV-LM` 绑定 grant 与哈希。
   若请求尺寸超出包络或涉及新矩形，则必须先取得画室签名的批次增补/新许可
   版本（在线内展墙可即时回连办理）——这是“何处要重交凭据”的边界。
2. **断网外展机 + 旧版许可 `LIC-PUBLIC-V1`——维持旧衍生图，不兑现新尺寸。**
   旧许可 profile 冻结为 `native-r0(48×32)` 与 `wall-public-v1(144×96)`、
   `on_demand=false`、`revocable=false`；`--offline` 核验其载体 11 项全过，
   144×96 发布图正常显示。用旧许可请求 300×200 被
   `PROFILE_NOT_IN_LICENSE` 拒绝并记录
   `last-hour/external-offline-attempt.json`。断网期间无处重交凭据；
   新尺寸只能在散场后经物理导出载体交付 **LIC-PUBLIC-V2**（新增 profile）
   或直接携带 R0 像素包 + 合格渲染器。
3. **原公示选挂不可取消。** 对 `LIC-PUBLIC-V1`/`CAR-PUBLIC-HANG-01` 的
   取消请求被 `PUBLIC_HANG_IRREVOCABLE` 拒绝并记录
   `last-hour/cancel-public-hang-attempt.json`；拒绝后原载体再次独立核验
   仍 10/10 通过，发布图哈希不变。公开上墙许可在“已上墙”后策略上不可撤销，
   这与 Git 原始提交不可改写、柜内已签收交付不可覆盖是同一条 append-only
   谱系原则。
4. **原衍生图哪些还能用**（完整处置表见报告 `disposition` 与
   `SCENARIO-REPORT.md`）：
   - `profiles/native-r0.png`、`profiles/wall-public-v1.png`、
     `carriers/public-hang/publish.png`、`carriers/external-machine/publish.png`：
     继续有效（R0 像素经对照证明跨 v1/v2 不变；公开许可不可撤销）。
   - `profiles/wall-internal-standard.png`（240×160 预生成）：内展标准档
     继续可用。
   - `last-hour/wall-internal-lastminute-300x200.png`：新尺寸按需产物，
     凭一次性 grant 与回执有效。
   - `carriers/internal-vault/review-plate-v2-*.png`：仅 `LIC-REVIEW-V2`
     内览有效，禁止进入任何展墙/公开载体。
   - Git `main` 的 `PLATE-v1` 原图与柜单 `RSV-…`：永久留存可溯源；
     不存在任何“含未公开区域的公开发布图”。

## 产物地图（`desk-run/`，每次 `desk_demo.py` 重建；已被 .gitignore）

```text
desk-run/
├── cabinet/                     # anon_station 柜状态 + deliveries/ 真实签收件
├── segments/v1|v2/*.b64          # 喂给柜 CLI 的真实分段正文（无尾换行）
├── witness-*.json、ticket-*.json
├── git-archive/                 # 作品 Git 归档仓库（main 原始提交）
│   ├── tiles/tile-0..3.frame.b64
│   ├── deliveries/RSV-*.json
│   ├── plates/PLATE-...-v1/     # image.png + manifest.json
│   └── ...
├── git-compare/                 # compare/segment-replace 的 worktree（对照树）
│   ├── tiles/tile-3.frame.b64   # 已换成 v2 另版
│   ├── plates/PLATE-...-v2/
│   └── changes/CHG-TILE3-R2.json
├── authority/approval.key        # 审批权威密钥（0600）
├── selection/selection.key      # 评选侧密钥 + receipts.jsonl + used-grants.json
├── plates/PLATE-...-v1.png|v2.png
├── packs/R-PUBLIC-CORNER.pack.json   # 仅 R0 像素的批准像素包（0600）
├── profiles/*.png + derivatives-manifest.json  # 预生成合格图（选项 A）
├── carriers/
│   ├── public-hang/             # 原公示上墙载体（publish.png + 批次/许可/回单/清单/trust/verdict）
│   ├── external-machine/        # 断网外展机载体副本 + offline-verdict.json
│   └── internal-vault/          # 仅供内览的 v2 全图载体
├── last-hour/                   # 凭证、请求、render grant、新尺寸图、回单、两次拒绝记录
├── audit/confidentiality-control.json + 证据 PNG
└── reports/scenario-report.json + SCENARIO-REPORT.md + git-*.txt
```

## 代码地图

```text
image_desk/
├── codec.py        # 零依赖 PNG 编解码（含全部滤镜）、Canvas、3x5 点阵字体
├── artwork.py      # 96x64 教学图 v1/v2、2x2 布局、TILEF1 帧、组装与混件拒绝
├── pixels.py       # Rect、裁剪、最近邻/双线性、像素包、替换对照与审计原语
├── gitarchive.py   # Git 仓库/分支/worktree/diff/树级组装/溯源
├── approval.py     # 密钥根、批次/许可/墙凭证/render grant、profile 与墙规格、策略
├── selection.py    # 评选侧：回执、一次性 grant、载体封装与独立核验
├── errors.py       # 稳定错误码（退出码 10–22）
├── clock.py        # IMAGE_DESK_NOW 确定性时钟
└── cli.py          # png-info / verify-bundle / assemble-tree
desk_demo.py        # 端到端情景编排 + 58 项断言 + 报告
tests/test_image_desk.py
baseline_checks/desk_git_compare.py
baseline_checks/desk_confidentiality_control.py
```

## 复现实验建议

```bash
python3 desk_demo.py                 # 重建 desk-run/，末尾打印 DESK DEMO PASSED
python3 -m unittest discover -s tests
python3 baseline_checks/desk_git_compare.py
python3 baseline_checks/desk_confidentiality_control.py

# 评委可独立抽查（不必信任情景脚本的内存结论）：
python3 -m image_desk verify-bundle --bundle desk-run/carriers/public-hang
python3 -m image_desk verify-bundle --bundle desk-run/carriers/external-machine --offline
python3 -m image_desk assemble-tree --archive desk-run/git-archive \
    --ref compare/segment-replace --out /tmp/v2-from-git.png
cmp desk-run/carriers/public-hang/publish.png \
    desk-run/audit/reexport-from-v2-compare-tree.png   # 字节相同
```
