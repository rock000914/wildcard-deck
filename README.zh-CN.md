# Wildcard Deck

🌐 [English](README.md) · [日本語](README.ja.md) · **简体中文** · [한국어](README.ko.md)

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![PySide6](https://img.shields.io/badge/UI-PySide6-41CD52)
![Platform](https://img.shields.io/badge/Platform-Windows-0078D6?logo=windows&logoColor=white)
![Status](https://img.shields.io/badge/Version-2.5-orange)

**类别：** Wildcard Desktop Manager
**功能：** 创建、编辑、整理和搜索通配符

一款集中管理 Stable Diffusion 通配符的桌面应用。

Wildcard Deck 让不断增长的 `.txt` 通配符文件集合保持有序、可搜索、可视化 — 缩略图、自定义标签、收藏、LoRA 识别，以及通过 sd-webui API 生成缩略图，全部在一个用 PySide6 构建的 GUI 中完成。

> 主要在 Windows 上开发和测试。

## 示例图片

![Wildcard Deck 示例](docs/images/sample.svg)

*这是用于说明的 AI 生成模拟图，并非实际截图。缩略图已替换为示例素材。*

## 功能

### 库与搜索

- 加载、编辑和保存 `.txt` 通配符文件
- 通过带各文件夹计数的目录树浏览
- 跨文件名、文件内容、自定义标签和 LoRA 名称搜索
- 复制时可选择是否包含 LoRA 标签
- 从 `sd-dynamic-prompts` 和 `wildcard-gallery` 库导入（复制 / 移动）
- 从右键菜单重命名卡片
- 用 Shift+点击 / 拖拽矩形进行资源管理器风格的范围选择
- 在目录树中创建、重命名和移动文件夹（支持拖放）

### 缩略图与画廊

- 整个库的缩略图网格
- 通过 StabilityMatrix / Forge 风格的 sd-webui API（`sdapi`）生成缩略图并保存为 `.webp`
- 将任意现有图片指定为缩略图 — 无需生成
- 每张卡片可添加多张图片（第 2 张、第 3 张……），双击以翻页动画浏览（`2/3` 标记显示位置；Ctrl+双击仍复制全文）
- 仅删除缩略图图片本身 — 按页从右键菜单删除 — 而不删除通配符（送入回收站 / 废纸篓，可恢复）
- 在后台线程中批量生成缺失的缩略图，不冻结 UI
- 生成时组合随机通配符，获得更多样的预览

### 创建通配符

- 角色标签页加动态自定义标签页（用“+”自行添加）
- 按服装 / 变体构建和管理提示词
- 在创建对话框内预览缩略图
- 颜色编码的 LoRA 标签，一眼看清正在使用的 LoRA
- 标签删除模式，状态清晰可见（按钮和边框颜色）

### 收藏与 LoRA / 基础模型

- 星标收藏，并从目录树筛选收藏
- 从 `cm-info.json` 和 safetensors 头自动检测 LoRA 的基础模型
- 卡片上的基础模型徽章 — `ill`（Illustrious）、`ani`（Anima）、`mix` — 并可按基础模型筛选
- 尚未创建通配符的 LoRA 列表，可按基础模型筛选

### sd-webui API 集成

- 带 JSON 响应验证的连接测试
- 获取 checkpoint 列表
- API 状态指示器中的实时生成状态
- ADetailer 支持

## 存储结构

```text
library/
├── wildcards/                    # Wildcard files (.txt)
│   └── Position/
│       ├── character1.txt
│       └── character1.txt.wcm.json   # Custom tags (sidecar)
└── thumbnails/                   # Thumbnails (.webp)
    └── Position/
        ├── character1.preview.webp   # 1st image
        └── character1.g2.webp        # 2nd and later images (.g3, .g4, …)

wildcard_deck.db   # SQLite index (for fast browsing of large libraries)
config.json           # Settings
ui_state.json         # UI state (sort order, splitter positions, …)
```

自定义标签保存在每个 `.txt` 旁边的 `.wcm.json` 伴随文件中，因此通配符文件本身保持纯文本和可移植性。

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

在 Windows 上也可以双击 `run_wildcard_deck.bat`，它会在无控制台窗口的情况下启动应用。

### 语言

在**设置 → 通用 → 语言**中可在 日本語、English、한국어 和 中文（简体）之间切换。
选择会保存为 `config.json` 中的 `ui_language`，无需重启立即生效。
翻译位于 `wildcard_deck/i18n/<code>.json`（以日语原文为键的对照表）；
没有翻译的字符串会回退显示日语。

## 首次设置

1. 打开**设置**标签页并检查：

   - **库根目录** — 通配符的存储位置（默认：`library/wildcards`）
   - **缩略图根目录** — 缩略图的存储位置（默认：`library/thumbnails`）
   - **API 基础 URL** — 你的 sd-webui API 端点（默认：`http://127.0.0.1:7860`）
   - **导入源路径** — 如果已有 `sd-dynamic-prompts` / `wildcard-gallery` 文件夹，在此指定

2. 点击**重新加载**扫描你的库。

生成缩略图需要正在运行的 sd-webui 兼容 API（例如 AUTOMATIC1111、Forge 或 StabilityMatrix）。浏览、搜索、编辑和将现有图片指定为缩略图无需 API 即可工作。

## 项目结构

| 文件 | 作用 |
| --- | --- |
| `app.py` | 入口点 |
| `wildcard_deck/main_window.py` | 主窗口 |
| `wildcard_deck/api.py` | sd-webui API 客户端 |
| `wildcard_deck/repository.py` | SQLite + 文件系统操作 |
| `wildcard_deck/models.py` | 数据模型（`AppSettings`、`WildcardEntry`） |
| `wildcard_deck/config.py` | 设置持久化 |
| `wildcard_deck/i18n.py` | UI 语言切换（控件翻译、目录加载） |
| `wildcard_deck/i18n/*.json` | 英文 / 韩文 / 中文翻译目录 |
| `wildcard_deck/theme.py` | 设计系统 — 颜色、尺寸、控件构建器（外观的单一来源） |
| `wildcard_deck/icons.py` | 以 2 倍分辨率绘制的线条图标 |
| `wildcard_deck/thumbnail_model.py` | 缩略图列表模型与委托 |
| `wildcard_deck/thumbnail_workers.py` | 缩略图加载工作线程 |
| `wildcard_deck/single_thumbnail_worker.py` | 单张缩略图生成工作线程 |
| `wildcard_deck/workers.py` | 后台工作线程 |
| `wildcard_deck/widgets.py` | 共享控件 |
| `wildcard_deck/tag_editor.py` | 标签编辑器控件 |
| `wildcard_deck/new_wildcard_dialog.py` | 新建通配符对话框 |
| `wildcard_deck/settings_dialog.py` | 设置对话框 |
| `wildcard_deck/ui_utils.py` | 文件管理器辅助函数与共享上下文菜单 |
| `wildcard_deck/logging_setup.py` | 日志设置 |

## 路线图

- 自动化测试
- 将大型列表视图迁移到 `QAbstractTableModel + QTableView`，以支持更大的库
- 通配符批量重命名
- 同时监控多个 API 端点
- 基于规则的缩略图自动生成
- 深色 / 浅色主题切换
- 导出为 CSV / JSON

## 已知限制

- GUI 基于 PySide6；如果在超大规模下列表性能成为瓶颈，计划迁移到表格模型。
- 测试覆盖仍有限 — 一些路径尚未被自动化测试覆盖。
- Windows 是主要目标；某些功能（例如打开文件管理器、路径处理）偏向 Windows。

## 更新日志

各版本的摘要见 [CHANGELOG.md](CHANGELOG.md)。完整详细的开发历史（日语）保存在 [README.ja.md](README.ja.md) 中。

当前版本：**v2.5 (2026-11-03)** — 采用专业素材浏览器设计系统重做 UI、提示词标签复制/搜索操作、带翻页动画的多图缩略图，以及将现有图片指定为缩略图。

## 许可证

尚未指定（TBD）。
