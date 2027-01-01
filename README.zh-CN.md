# Wildcard Deck

🌐 [English](README.md) · [日本語](README.ja.md) · **简体中文** · [한국어](README.ko.md)

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![PySide6](https://img.shields.io/badge/UI-PySide6-41CD52)
![Platform](https://img.shields.io/badge/Platform-Windows-0078D6?logo=windows&logoColor=white)
![Languages](https://img.shields.io/badge/Languages-EN%20%7C%20JA%20%7C%20ZH%20%7C%20KO-6C757D)

**类别：** Wildcard Desktop Manager  
**功能：** 创建、编辑、整理、搜索、组合通配符，并发送至 ComfyUI / sd-webui

一款集中管理 Stable Diffusion 通配符的桌面应用。

Wildcard Deck 让不断增长的 `.txt` 通配符文件保持有序、可搜索、可视化 — 集多图缩略图、自定义标签、收藏、LoRA / 基础模型识别、提示词修饰、角色组合器、ComfyUI 一键入队，以及 sd-webui 兼容 API 缩略图生成于同一个 PySide6 GUI 中。

> 主要在 Windows 上开发和测试。

## 示例图片

![Wildcard Deck 示例](docs/images/sample.svg)

*用于说明的 AI 生成模拟图，并非实际截图。缩略图已替换为示例素材。*

## 主要功能

### 库与整理

- 加载、编辑和保存 `.txt` 通配符文件
- 带各文件夹计数的目录树，支持创建、重命名和移动文件夹（支持拖放）
- Shift+点击 / 拖拽矩形的资源管理器风格多选
- 右键重命名，以及移动同名冲突策略（跳过 / 重命名 / 覆盖并移至回收站）
- 从 `sd-dynamic-prompts` 和 `wildcard-gallery` 库导入（复制 / 移动）
- 只读完整性检查报告（卡片与数据库差异、孤立缩略图、缺失伴随文件、无效收藏）
- 所有删除操作（卡片、文件夹、缩略图、备份、临时文件）统一移至回收站

### 高级搜索与筛选

- 查询运算符：AND（`&` / 空格）、OR（`|`）、排除（`-` / `!`）、短语（`"..."`）、括号分组（`(...)`）
- 字段筛选：`lora:` `name:` `tag:` `folder:` `body:`
- 状态筛选：`has:thumb` `has:lora` `is:fav` `is:natural` `is:tags`
- 正则表达式与全词匹配、跨文件夹搜索、搜索历史保存与补全
- 收藏筛选与基础模型筛选
- LOST LoRA 卡片检测、显示切换、仅查看 LOST，以及 LoRA 名称批量替换（含试运行确认）

### 提示词编辑、修饰与组合器

- 可点击的提示词标签筹码（单击复制；右键编辑 / 复制 / 搜索）
- LoRA 标签颜色高亮（`<lora:...>`、`<lyco:...>`），支持含 / 不含 LoRA 复制
- 面向自然语言提示词的视角与表情预设修饰
- 固定姿势 + 角色组合器

### 缩略图与画廊

- 带缩放滑块的 `.webp` 缩略图网格
- 每张卡片支持多张图片（`.preview.webp`、`.g2.webp`、`.g3.webp`……），双击翻页动画与页码指示（`2/3`）；Ctrl+双击复制全文
- 无需 API 即可将现有图片设为缩略图（自动缩放保存为 `.webp`）
- 覆盖缩略图前的单代备份（`_thumb_backup/`）与恢复
- 后台批量生成缺失缩略图，支持预设、随机通配符组合、试运行预览及会话内暂停/恢复

### 创建通配符

- 角色标签页加动态自定义标签页（用 “+” 添加）
- 按服装 / 变体管理提示词并在对话框内预览缩略图
- 浏览尚未创建通配符的 LoRA 列表（可按基础模型筛选）

### ComfyUI 集成

- 从当前卡片或组合提示词一键**发送到 ComfyUI** 生成队列
- 同时支持 **UI 格式 JSON** 与 **`Export (API)` 格式 JSON**（SD1.5 / SDXL / Flux / Anima）
- 自动处理 `Note`、`MarkdownNote`、`Reroute`、`PrimitiveNode`、静音/旁路节点与字典形式 `widgets_values`
- 仅按需请求 `/object_info/{class_type}` 并缓存，大幅加快发送速度
- 每次发送自动随机化种子，并提供即时状态反馈（气泡提示 + 按钮状态切换）
- 在节点标题中包含 `Positive` 或 `Wildcard Deck` 可显式指定提示词注入节点
- 支持含 LoRA 文本加载节点的工作流（如 `ComfyUI-Lora-Manager` 的 `LoRA Text Loader`）；若工作流不支持自动解析 `<lora:...>` 标签，会在通知中提示
- 包含嵌套子图或特殊 JS 控件的工作流建议使用 ComfyUI 的 **Export (API)** 格式 JSON

#### 推荐 ComfyUI 工作流

![推荐 ComfyUI 工作流](docs/images/comfyui_recommended_workflow.jpg)

仓库内附有可直接使用的模板：[`docs/workflows/wildcard_deck_comfyui_recommended.json`](docs/workflows/wildcard_deck_comfyui_recommended.json)。

- 可直接从 Wildcard Deck 发送的提示词中自动加载 `<lora:...>` 标签（包括省略权重的 `<lora:name>`），在 CLIP 编码前自动移除 LoRA 标签，并提供可视化分辨率选择与 A1111 兼容 PNG 元数据写入。
- 所需自定义节点：`ComfyUI-Lora-Manager`、`rgthree-comfy`、`ComfyUI-Resolution-Master`。
- 请将示例中的 Anima UNET / CLIP / VAE / Turbo LoRA 文件名替换为本地模型（SDXL / Flux 可替换为对应加载器）。

### sd-webui API 集成

- 兼容 AUTOMATIC1111、Forge 与 StabilityMatrix 的 sd-webui API（`/sdapi/v1/txt2img`）
- 连接测试（JSON 响应验证）、Checkpoint 列表获取、实时 API 状态指示器、ADetailer 支持
- 可选自动启动/关闭本地生成服务（仅关闭由本应用启动的进程）

### LoRA 与基础模型识别

- 从 `cm-info.json` 与 safetensors 头自动检测基础模型（带缓存）
- 卡片徽章 — `ill`（Illustrious）、`ani`（Anima）、`mix` — 及按基础模型筛选

## 存储结构

```text
library/
├── wildcards/                        # 通配符文件（.txt）
│   └── Position/
│       ├── character1.txt
│       └── character1.txt.wcm.json   # 自定义标签等伴随文件
└── thumbnails/                       # 缩略图（.webp）
    ├── Position/
    │   ├── character1.preview.webp   # 第 1 张
    │   └── character1.g2.webp        # 第 2 张及以后（.g3, .g4, …）
    └── _thumb_backup/                # 单代回滚备份（.bak）

wildcard_deck.db      # SQLite 索引
config.json           # 设置
ui_state.json         # UI 状态（排序、分割栏位置、搜索历史等）
```

自定义标签保存在每个 `.txt` 旁的 `.wcm.json` 伴随文件中，通配符本体保持纯文本和可移植性。

## 快速开始

### 环境要求

- Windows（推荐 / 主要测试环境）
- Python 3.10+
- PySide6、Pillow、requests — 见 `requirements.txt`

### 安装

```bash
git clone https://github.com/rock000914/wildcard-deck.git
cd wildcard-deck
pip install -r requirements.txt
```

### 运行

```bash
python app.py
```

在 Windows 上也可双击 `run_wildcard_deck.bat`，无控制台窗口启动。

### 语言

在**设置 → 通用 → 语言**中切换 日本語 / English / 한국어 / 中文（简体），保存于 `config.json` 的 `ui_language`，无需重启立即生效。翻译文件位于 `wildcard_deck/i18n/<code>.json`，未翻译条目回退至日语。

## 首次设置

1. 打开**设置 → 通用**并配置：
   - **库根目录**（默认 `library/wildcards`）
   - **缩略图根目录**（默认 `library/thumbnails`）
   - **LoRA 文件夹**（用于基础模型识别与 LOST 检测）
   - **API 基础 URL**（默认 `http://127.0.0.1:7860`）与可选自动启动命令
   - **ComfyUI URL**（默认 `http://127.0.0.1:8171`）
   - **ComfyUI 工作流**（UI 或 API 格式 JSON 路径）
   - **导入源路径**（可选：`sd-dynamic-prompts` / `wildcard-gallery`）
2. 点击**重新加载**扫描库。

浏览、搜索、编辑、组合以及将现有图片设为缩略图均无需启动生成服务。

## 项目结构

| 文件 | 作用 |
| --- | --- |
| `app.py` | 入口点 |
| `wildcard_deck/main_window.py` | 主窗口 |
| `wildcard_deck/api.py` | sd-webui 兼容 API 客户端 |
| `wildcard_deck/comfyui_client.py` | ComfyUI 工作流转换与队列客户端 |
| `wildcard_deck/generation_service.py` | 本地生成服务启停控制 |
| `wildcard_deck/repository.py` | SQLite 索引、文件操作与回收站辅助 |
| `wildcard_deck/integrity.py` | 只读完整性与孤立文件检查 |
| `wildcard_deck/models.py` | 数据模型（`AppSettings`, `WildcardEntry`） |
| `wildcard_deck/config.py` | `config.json` / `ui_state.json` 持久化 |
| `wildcard_deck/search_query.py` | 搜索查询解析与筛选编译 |
| `wildcard_deck/prompt_modifier.py` | 视角与表情提示词修饰 |
| `wildcard_deck/slot_composer.py` | 固定姿势角色组合器逻辑 |
| `wildcard_deck/thumbnail_presets.py` | 缩略图生成预设 |
| `wildcard_deck/thumbnail_generation_dialog.py` | 批量缩略图生成对话框 |
| `wildcard_deck/random_generation_dialog.py` | 随机生成对话框 |
| `wildcard_deck/new_wildcard_dialog.py` | 新建通配符对话框 |
| `wildcard_deck/settings_dialog.py` | 设置对话框 |
| `wildcard_deck/tag_editor.py` | 标签筹码编辑器 |
| `wildcard_deck/thumbnail_model.py` | 缩略图列表模型与委托 |
| `wildcard_deck/thumbnail_workers.py` | 缩略图加载工作线程 |
| `wildcard_deck/single_thumbnail_worker.py` | 单张缩略图生成工作线程 |
| `wildcard_deck/workers.py` | 后台扫描与批处理线程 |
| `wildcard_deck/widgets.py` | 共享控件 |
| `wildcard_deck/theme.py` | 设计系统令牌与控件构建器 |
| `wildcard_deck/icons.py` | 2 倍分辨率线条图标 |
| `wildcard_deck/i18n.py` | 界面语言切换与目录加载 |
| `wildcard_deck/i18n/*.json` | 英 / 韩 / 中翻译目录 |
| `wildcard_deck/ui_utils.py` | 文件管理器辅助与共享右键菜单 |
| `wildcard_deck/logging_setup.py` | 轮转日志设置 |
| `docs/workflows/wildcard_deck_comfyui_recommended.json` | 推荐 ComfyUI 工作流模板 |
| `tests/` | 自动化单元与离屏 GUI 测试 |

## 运行测试

```bash
python -m unittest discover -s tests
```

说明：`tests/test_comfyui_client.py` 直接运行时包含对 `http://127.0.0.1:8171` 的实时连接检查。

## 更新日志

详见 [CHANGELOG.md](CHANGELOG.md)。

## 许可证

尚未指定（TBD）。
