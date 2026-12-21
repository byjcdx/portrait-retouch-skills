# 蒙版、图层合成与校验：实际调用指南

本路径把生成接口与最终人物像素分离。生成负责背景素材；独立工具负责保留原人物、允许范围、调色与可核查合成。不能用“已向模型强调保真”替代模块调用。

## 1. 能力与边界

| 模块 | 已提供的调用 | 限制及替代 |
|---|---|---|
| 原片基准 | `protected_edit.py normalize` | RGB/RGBA8、不透明、单帧 PNG/JPEG；保存原文件完整字节和基准哈希。拒绝 RAW、16 位、CMYK，不静默降位深 |
| 初始蒙版 | 实际可用编辑器／抠图插件；`extract-alpha` 提取其 Alpha | 本脚本不自动识别人像，也不承诺发丝级抠图。外部 RGB 丢弃；半透明边缘仍需精修与复核 |
| 蒙版复核及 API 导出 | `protected_edit.py masks` | 检查尺寸、二值区域、互斥关系及可选器官保护；叠色图供人工检查，不能判断漏选了哪根发丝 |
| 背景素材 | 当前图像生成工具；可选 `openai_mask_background.py` | 当前工具不暴露 mask 时不传虚构参数；官方 mask 也只是生成引导 |
| 确定性合成 | `protected_edit.py compose` | 固定坐标、线性光 sRGB，硬保护区精确复制源值；不自动缩放、对齐或猜色彩空间 |
| 人物调整 | `adjustments.json` 与 `render` | 实现可开关的局部曝光与 RGB 增益，不声称已实现曲线、修复笔刷、D&B 自动诊断或 PSD 原生调整层 |
| 校验 | `protected_edit.py verify`，compose 内置落盘复查 | 只证明给定硬蒙版内的 RGB8 样本一致，不证明蒙版语义完整、全图审美或身份识别 |

依赖 Python 3.9+、Pillow、NumPy、Pillow 的 LittleCMS 支持。先检查解释器与库；缺失时使用环境已提供的图像运行时或说明依赖，不在用户全局环境盲装。本脚本不联网。高位深工程应在实际支持的色彩管理编辑器中执行同一分层流程，并使用保留原位深的数组比较器；不能用本脚本得到 8 位通过报告来认证 16 位母版。

本技能允许并要求在生成接口外使用确定性脚本处理图片，这是明确的混合编辑路径。只需背景素材时继续使用现有生成工具；不存在可靠合成能力时不能降级为整图生成人物。

## 2. 原片与坐标

1. 保存原文件、方向、分辨率、ICC、位深及已知 AI 历史。未经修饰基准不烘焙人物曝光或风格。
2. `normalize` 应用 EXIF 方向并建立嵌入 ICC 的 sRGB 无损基准；颜色转换会改变数值，记录在 `baseline.json`，其后比较以这个基准为准，不能宣称与 RAW 样本逐值相等。缺少 ICC 时先确认色彩空间，仅在有依据时使用 `--assume-srgb`。
3. 蒙版必须基于方向已经固定的基准制作。全流程保留同一画布、坐标与尺寸；不得为匹配生成结果而缩小人物基准。
4. 生成尺寸与基准不一致时，只对背景建立明确的缩放／裁切／填充映射并记录原尺寸、目标尺寸和变换；检查构图、遮挡及边缘后再合成。没有可信映射时停止；放大背景不叫恢复原片细节。脚本会拒绝不同尺寸。
5. 背景归一化时用 `--match-profile` 采用人物基准的同一 ICC。脚本拒绝合成不同 ICC 字节的图层，避免隐式颜色变换；规范化本身不是人物精修。

## 3. 三类蒙版与器官复核

全部蒙版为同尺寸、无 EXIF 旋转的 8 位灰度 PNG：

- `alpha.png`：255 为不透明原人物／指定保留对象，0 为可用背景，1–254 为半透明过渡。它是原前景的不透明度，不是 API 编辑蒙版。
- `hard.png`：只含 0/255；白色为必须逐值不变的不透明保护核心。必须非空，且全部落在 Alpha=255。包括可辨五官内部、发束内部、脸与耳、服饰、设备、手及指定其他人物；不把牙缝、鼻孔或黑色设备误当背景洞。
- `edit.png`：只含 0/255；白色表示允许背景素材影响的区域，允许包含明确的半透明过渡，不能碰硬保护区或 Alpha=255 的对象。黑色保留原片环境和主体，不因抠图 Alpha=0 就自动允许改变。
- 可选 `critical.png`：独立标记眼、鼻、口、耳、手指、设备等关键内部区域，必须非空且全部被 hard 覆盖。它提供第二份覆盖检查，不能自动证明解剖结构正确。

查看叠色预览并放大原片检查：瞳孔和虹膜、睫毛眼睑、唇缘与牙齿、耳返线与耳廓、手指及指缝、首饰、话筒网格和连接、衣物半透明材质、发丝及运动模糊边缘。指定保留的其他人物同样覆盖。软件自动分割只是起点；不能把硬保护区縮到一小块来通过检查。

自动抠图示例：仅当已安装且授权的 `runway_remove_image_background` 实际可调用时，用其返回的透明 PNG 作为候选蒙版来源；先核实当次尺寸上限、费用与文件上传要求。通过 `extract-alpha` 仅提取 Alpha，保留人物 RGB 来自原片。该插件的可调用性和服务效果不是本技能已完成的验证。高分辨率素材不为适配服务静默缩小；代理蒙版映射需明确记录并逐边复核，分割不等于精细抠图。

## 4. 背景生成接口

官方 [蒙版编辑指南](https://developers.openai.com/api/docs/guides/image-generation#edit-an-image-using-a-mask) 明确：GPT Image 将蒙版作为引导，不保证精确遵循轮廓；多图输入时蒙版作用于第一张图。[Images 编辑接口](https://developers.openai.com/api/reference/resources/images/methods/edit) 的模型与参数须在实际接入时核对。

当前 `imagegen` 的可见参数没有 mask、图层或硬像素锁时，仅传其实际支持的原图参考和背景目标；其输出是背景候选，不是已保真人像。

可选官方适配器：`openai_mask_background.py` 使用官方 `/v1/images/edits`，发送一个输入、一张 PNG Alpha 蒙版和一次背景目标，`n=1`，不自动重试。要求明确选择当次可用的 GPT Image 模型和合法输出参数，运行时通过 `OPENAI_API_KEY` 环境变量提供凭据；不读取密钥文件、不把密钥写到技能或报告，不假定 Codex 登录提供 API 凭据。

- API 蒙版中 Alpha=0 指示编辑，Alpha=255 指示保留；`masks` 从 edit 导出这个方向。它与原人物合成 Alpha 用途不同，不能混用。
- 输入和蒙版须同画布、同格式并含蒙版 Alpha，遵循当次文件大小限制。代理图仅用于生成，原人物母版保持原尺寸；映射过程记入执行记录。
- 默认不发请求，仅检查输入并输出请求摘要；在用户已经授权该 API 路径及调用范围时，添加 `--execute` 执行，无须就同一授权再确认。仅修改技能不构成实际生图任务。
- API 成功不等于人物锁定；仅使用允许背景区域，并检查可见区域的重复人像、肢体、轮廓残影及边缘污染。
- 不把一次 HTTP 请求等同于候选数或成本保证；适配器记录尝试数与结果状态。超时／异常结果可能未知，核对后再决定是否按已有重试授权继续。

## 5. 合成与非生成式调整

设原片基准为 S，背景为 B，人物 Alpha 为 A，可编辑背景区域为 E。无人物调整时，E 内用线性光 `A*S + (1-A)*B`，E 外直接复制 S；A=1 的不透明区直接复制 S，避免浮点往返改变原值。

人物调整只从 S 计算，使用各自的局部蒙版，再按相同规则合成。调色不访问 AI 人物像素；调整关闭后应能重新得到背景合成基准。脚本支持曝光 EV 和线性 RGB 增益，可组合多个局部曝光层完成有依据的明暗调整；其参数不自动等价于摄影软件白平衡温度。会报告新增截断通道，出现截断须检查并降低强度。

半透明边缘的原片 RGB 已混有旧背景，直接 Alpha 混合可能留下旧背景残色或双轮廓；公式不会自动估计纯前景颜色。明显残色需在真实抠图／编辑工具中做有记录的非生成式边缘去污染，保留原层，且只能作用于批准的边缘范围。附带脚本未实现此类去污染；不能为了完成任务假称已处理，必要时保留相容背景或停止交付。器官硬边缘不作为任意融合带。

人物修复笔刷、纹理清理、曲线、选择性锐化等在实际支持的编辑器另建可关闭层；本脚本不能导入任意扁平“精修人物”来冒充经过认证的非生成式调整。原生编辑工程需另外提供相同开关状态下的校验图与调整范围证据。

## 6. 本地调用顺序

以下在当前已授权任务目录执行，路径替换成实际绝对路径。`retouch_python` 指向具备上述依赖的 Python，`retouch_skill_dir` 指向本技能目录；输出目录必须不存在，脚本不会覆盖旧母版。

```sh
"$retouch_python" "$retouch_skill_dir/scripts/protected_edit.py" normalize \
  --source /absolute/task/original.jpg --out /absolute/task/source-baseline

# 可选：仅提取外部工具生成的候选 Alpha；之后仍须人工精修、补 hard/edit 蒙版。
"$retouch_python" "$retouch_skill_dir/scripts/protected_edit.py" extract-alpha \
  --cutout /absolute/task/cutout.png --out /absolute/task/cutout-alpha

"$retouch_python" "$retouch_skill_dir/scripts/protected_edit.py" masks \
  --source /absolute/task/source-baseline/baseline.png \
  --alpha /absolute/task/alpha.png --hard /absolute/task/hard.png \
  --edit /absolute/task/edit.png --critical /absolute/task/critical.png \
  --out /absolute/task/mask-check

# 已选择官方 API 路径时先做不联网检查；实际调用需要已有授权及 --execute。
"$retouch_python" "$retouch_skill_dir/scripts/openai_mask_background.py" \
  --image /absolute/task/source-baseline/baseline.png \
  --mask /absolute/task/mask-check/api-mask.png \
  --prompt-file /absolute/task/background-prompt.txt --model "$retouch_image_model" \
  --out /absolute/task/api-background

# 背景尺寸先按经检查的映射对齐；无 ICC 时有依据才补 --assume-srgb。
"$retouch_python" "$retouch_skill_dir/scripts/protected_edit.py" normalize \
  --source /absolute/task/aligned-background.png \
  --match-profile /absolute/task/source-baseline/baseline.png \
  --out /absolute/task/background-baseline

"$retouch_python" "$retouch_skill_dir/scripts/protected_edit.py" compose \
  --source /absolute/task/source-baseline/baseline.png \
  --background /absolute/task/background-baseline/baseline.png \
  --alpha /absolute/task/alpha.png --hard /absolute/task/hard.png \
  --edit /absolute/task/edit.png --critical /absolute/task/critical.png \
  --adjustments /absolute/task/adjustments.json --out /absolute/task/composite-v1

"$retouch_python" "$retouch_skill_dir/scripts/protected_edit.py" render \
  --bundle /absolute/task/composite-v1 --disable-adjustments --out /absolute/task/adjustments-off

"$retouch_python" "$retouch_skill_dir/scripts/protected_edit.py" verify \
  --reference /absolute/task/source-baseline/baseline.png \
  --candidate /absolute/task/adjustments-off/final.png \
  --hard /absolute/task/hard.png --out /absolute/task/independent-check
```

无人物调色目标时省略 `--adjustments`；没有独立 critical 时省略该参数并记录人工器官覆盖检查。人物纹理与设备保护仍须检查，不能以“可选参数”忽略它们。

局部调整配置示例，蒙版路径相对于 JSON 所在目录；数字仅为结构示例，真实强度由原片和方案确定：

```json
[
  {"name":"受光区曝光","enabled":true,"kind":"exposure","ev":0.1,"mask":"skin-light.png"},
  {"name":"局部色差","enabled":false,"kind":"rgb_gain","gain":[1.01,1.0,0.99],"mask":"skin-color.png"}
]
```

每个调整蒙版只可落在 Alpha>0 的人物范围。修改分层包内 `adjustments.json` 的 `enabled` 或参数后 `render` 到新目录，即可单独开关并复算；原源层、背景和蒙版哈希变化会拒绝重建，应复核后建立新版本。

## 7. 分层交付与验收

- `source-baseline/original.bin` 是原文件的逐字节副本，原名称及格式来源在 `baseline.json`；不要因扩展名改变误称转码。连同原始文件或此副本一起保留。
- 合成包含完整 `source.png`、独立 `background.png`、`source-layer.png`、Alpha/hard/edit/可选 critical、各调整蒙版、`adjustments.json` 和 `manifest.json`。这是可重建的分层素材包，不是 PSD，也不声称拥有未实现的原生调整层。
- `background-only.png` 关闭所有人物调整，`final.png` 启用配置中的调整；`adjusted-source.png` 是复核用派生文件，不能替代原源层。
- `qa/report.json` 和 `protected-difference.png` 对落盘母版检查硬保护区；零差异要求 `changed_pixels=0`、`max_channel_error=0`、`mean_absolute_error=0`。`manifest.json` 另含不透明主体、未授权背景范围、调整越界、人物精修后的差异及截断记录。
- 开启调整的 hard 差异可为非零，必须全部在批准调整范围内；关闭调整的 hard 必须零差异。逐器官视觉对照仍必需。数值通过不能自动消除 `visual_review: pending`，未检查不能标合格。
- 报告退出码：0 为所执行检查通过，1 为保护区有差异，2 为输入／运行错误。任一错误、差异或边缘／器官失败即停止合格交付；不能靠重编码 JPEG、降位深、松阈值或改蒙版掩盖失败。
- 校验母版通过后再导出网页色彩空间、尺寸及压缩副本，检查外观；不要在有损 JPEG 或缩放副本上宣称原样本逐像素一致。未经检查的 ICC、软件打开效果和跨设备表现如实标未知。

## 8. 本技能验证范围

`scripts/test_protected_edit.py` 使用人工构造的图片验证硬保护、范围隔离、调色开关、蒙版错误、尺寸／ICC／位深拒绝及 API 请求构造与模拟响应；不上传真实人像，不调用收费生成。它证明本地技术约束，不证明自动抠图精度、真实头发去污染效果或官方 API 的实际服务可用性。真实案例必须按本指南重新验收。
