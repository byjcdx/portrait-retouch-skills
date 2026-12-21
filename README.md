# Portrait Retouch Skills · 可控 AI 人像精修

两套可以独立使用的中文 Codex Skill，分别处理人像精修的两个问题：**这张照片应该怎么修？换完背景后，怎样验证人物仍来自原片？**

例如，舞台照片中的 LED 网纹很抢眼，发丝和半透明衣料又与屏幕重叠。先判断哪些现场光值得保留，再单独制作背景。合成时让人物来自原片，把肤色和曝光调整放进可以关闭的图层。关闭调光后重新比对人物，开启调光后再检查修改范围。

| 任务 | 选择 | 主要产出 |
| --- | --- | --- |
| 分析原片、局部修复、商业光影设计、统一组照 | [celebrity-editorial](skills/celebrity-editorial/SKILL.md) | 分区诊断、处理建议、保留项和验收条件。按实际工具选择制作路径 |
| 保留人物换景、独立调光、交付前复核 | [controlled-celebrity-retouch](skills/controlled-celebrity-retouch/SKILL.md) | 可重建图层包、调光前后两份无损图、保护区与越界检查报告 |

## 从哪里开始

想了解设计思路，可先读[艺术决策](skills/celebrity-editorial/references/art-direction.md)和[工具选择](skills/celebrity-editorial/references/local-repair-routing.md)。想动手验证合成逻辑，可以直接运行下方离线测试，无需准备照片或 API 密钥。

### 安装 Skill

克隆仓库后，将需要的完整目录复制到本机 Skills 目录。以下命令适用于 macOS 和 Linux，仅安装尚不存在的版本。已安装的同名目录会保留。

```sh
git clone https://github.com/byjcdx/portrait-retouch-skills.git
cd portrait-retouch-skills
dest="${CODEX_HOME:-$HOME/.codex}/skills"
mkdir -p "$dest"
for name in celebrity-editorial controlled-celebrity-retouch; do
  if [ -e "$dest/$name" ]; then
    echo "已存在，跳过 $name"
  else
    cp -R "skills/$name" "$dest/"
  fi
done
```

在新会话中附上有权处理的原片，输入以下任一示例。每套目录包含自己的入口、界面配置和参考文档，可以只安装其中一套。

**示例一 · 舞台人像诊断**

> $celebrity-editorial 先分析这张舞台照。区分鼻翼掉妆、真实投影和舞台色偏，保留眼神与话筒阴影。请列出每个区域的处理动作、停止条件和验收方式，等我确认后再制作。

**示例二 · 人物保护与换景**

> $controlled-celebrity-retouch 将背景网纹换成银蓝光幕。保留脸、发丝、耳返线和衣摆，先检查保护蒙版。只生成无人背景，面部调光要能关闭。交付两份对照图、重建参数和保护区报告。

## 可控合成如何工作

| 阶段 | 操作 | 复核重点 |
| --- | --- | --- |
| 01 建立基准 | `normalize` 保存原件并校正方向，建立带 ICC 的 sRGB 工作基准 | 检查位深、尺寸和方向，避免静默缩放 |
| 02 确定边界 | `extract-alpha` 可提取外部抠图的透明度，`masks` 检查保护区与可编辑区 | 放大复查眼睑、耳饰、指尖和细发是否漏选 |
| 03 合成背景 | `compose` 只在允许区域按线性光混合背景，保留原片人物 | 观察半透明边缘的原背景残色和双影 |
| 04 分层调光 | `render` 重新计算蒙版内的曝光和 RGB 增益 | 关闭调整时能还原，开启后检查越界和高光截断 |
| 05 独立校验 | `verify` 重新读取落盘结果，与基准比较 | 检查指定保护区内每一个通道，再人工验收画面 |

**怎样读“零差异”**　关闭人物调整后，在相同尺寸、坐标、位深和色彩空间下，硬保护区内的 RGB 值应与工作基准逐像素一致。漏选的耳返线可能恰好在检查范围外，因此报告通过后仍须目视检查。半透明边缘、开启调光的版本及缩放后的发布图需要分别验收。

完整命令、蒙版约定、调整参数示例和输出文件见[可控合成调用指南](skills/controlled-celebrity-retouch/references/controlled-pipeline.md)。

## 运行离线测试

本地脚本使用 Python、NumPy 和带 LittleCMS 的 Pillow。以下命令从仓库根目录执行。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -s skills/controlled-celebrity-retouch/scripts -p 'test_*.py' -v
```

已在 Python 3.12.16、NumPy 2.3.5、Pillow 13.0.0 下通过 16 项测试。测试使用程序构造的小图和模拟响应，覆盖单像素单通道改动、线性光混合、蒙版冲突、色彩配置、输入位深、调整范围和重建等。可读[测试代码](skills/controlled-celebrity-retouch/scripts/test_protected_edit.py)查看断言。

## 使用边界与资料

- [合成脚本](skills/controlled-celebrity-retouch/scripts/protected_edit.py)只在本地执行，支持符合指南要求的 8 位单帧输入。需要另行准备并复核蒙版。自动人像分割、修复笔刷和原生 PSD 输出需要其他工具。
- [可选背景接口](skills/controlled-celebrity-retouch/scripts/openai_mask_background.py)默认只预检。显式传入 `--execute` 后，脚本会读取环境变量 `OPENAI_API_KEY`，向外部服务发送输入图片、蒙版和提示词，可能产生费用。即使只编辑背景，输入图片仍可能包含完整人物。请先确认素材使用范围，勿将密钥写入仓库。
- [68 节技法原稿](skills/celebrity-editorial/references/editorial-source.md)保留早期技法与示例。实际执行以所选 Skill 的入口、原片条件和已确认方案为准。[风格研究记录](skills/celebrity-editorial/references/style-and-evidence.md)区分公开教程、成片观察和实现建议。
- 仓库只包含说明、配置、参考文档与代码，不附人像原片、成片、聊天记录、客户工程或网站。实际项目的照片、蒙版和报告请另行保存。
