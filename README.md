# device_archive_tool

跨设备文件归档工具 —— 把散落在 Windows / iPhone / Android / Mac 上的照片、视频、文档按时间线汇入一个统一的 SQLite 索引，便于按日期范围查找/对比/去重。

> 前身：`iphone_scan_tool` v2。本工具把它从"单设备 iPhone 扫描"升级为"多设备归档"，并保留 v2 所有 Windows 扫描经验（junction 递归防护、EXIF 读取等）。

## 项目状态

- **定位**：个人数字资产归档，**自用不商业化**
- **优先级**：低于 stock_quant，用空档推进
- **当前阶段**：Phase 1 骨架 ✅（本次搭好）

## 目录结构

```
device_archive_tool/
├── core/                核心层（设备无关）
│   ├── index.py         SQLite 统一索引（files / devices / scan_batches）
│   ├── scanner.py       Scanner 基类 + ScanFilter
│   └── metadata.py      EXIF (PIL) + 视频元数据 (hachoir)
├── adapters/            设备适配层（每端一个文件）
│   ├── windows.py       ✅ 完整实现（复用 v2 的 iter_files）
│   ├── ios.py           🚧 stub（Phase 2）
│   ├── android.py       🚧 stub（Phase 2）
│   └── macos.py         🚧 stub（Phase 2）
├── data/                SQLite 落盘目录（gitignore）
│   └── archive.db
├── cli.py               命令行入口
├── run.bat              Windows 启动脚本（CRLF）
└── README.md
```

## 快速开始

依赖（可选，装了能读更多元数据）：

```bash
pip install Pillow hachoir
```

扫描 D 盘 2024 年所有图片/视频：

```bash
python cli.py scan --device windows --root D:/ --since 2024-01-01 --until 2024-12-31 --kind image --kind video
```

查询索引中最近修改的照片：

```bash
python cli.py query --kind image --limit 50
```

查看统计：

```bash
python cli.py stats
python cli.py devices
```

扫描并顺便算 SHA256（慢一些，但可用于去重）：

```bash
python cli.py scan --device windows --root D:/ --compute-hash --compute-phash --max-hash-size-mb 500
```

对已入库但没算 hash 的老数据补算：

```bash
python cli.py rehash --kind image               # 补 SHA256
python cli.py rehash --kind image --phash       # 补感知 hash
```

找重复：

```bash
# 精确重复（SHA256）
python cli.py dupes --min-size-mb 1 --show 30

# 近似重复（pHash Hamming 距离，自动过滤低熵/<50KB 的垃圾图标）
python cli.py dupes --near --threshold 5 --show 20
```

扫 iPhone（需 iTunes + 信任对话框）：
```bash
python cli.py scan --device ios --since 2024-01-01
```

扫 Android（需 ADB + 授权 USB 调试）：
```bash
python cli.py scan --device android --since 2024-01-01
```

扫远程 Mac（需 ssh key 已 copy）：
```bash
python cli.py scan --device macos --host 10.243.90.221 --user cak --since 2024-01-01
```

## 路线图（分阶段）

### ✅ Phase 1 — MVP 核心（已完成）
- GUI 端口：**8768**（8765 math_exam / 8766 stock_quant / 8767 web_scrapers dashboard / 8768 本工具）
- [x] SQLite 统一 schema（`files` / `devices` / `scan_batches`）
- [x] Scanner 基类 + ScanFilter
- [x] Windows 适配器（复用 v2 的 junction 防护）
- [x] EXIF / 视频元数据提取
- [x] CLI: scan / query / stats / devices
- [x] SHA256 全文件 hash（流式，不爆内存）
- [x] pHash 图片感知 hash（dHash，零额外依赖）
- [x] rehash 子命令（对已入库记录补算）
- [x] dupes 子命令（按 sha256 找重复，估算可回收空间）
- [x] 冒烟测试（42 张扫+补算+构造重复端到端通）

### ✅ Phase 2 — 设备覆盖 + 近似去重（已完成）
- [x] pHash 近似去重 `dupes --near --threshold N`（Union-Find 聚类 + 低熵过滤 + 小图过滤）
- [x] iOS adapter（pymobiledevice3 AFC / DCIM，async 封装为同步接口）
- [x] Android adapter（ADB `find -printf '%s|%T@|%p\n'`，带 stat 兜底）
- [x] macOS adapter（SSH + `find -print0 | xargs stat -f '%z|%m|%N'`）
- [x] D 盘真实全扫（57920 files，152s，84 组精确重复 589MB 可回收，10 组近似重复）

### 🚧 Phase 3 — GUI 时间轴
- [ ] Streamlit 时间轴视图（复用 stock_quant 技术栈）
- [ ] 按月/周分组 + 缩略图
- [ ] 跨设备合并视图
- [ ] HTML/CSV 报告导出

### 🚧 Phase 4 — 自动化
- [ ] 增量扫描（比对 scan_batch）
- [ ] schtask 定时（参考 web_scrapers）
- [ ] 异常告警（可选）

## 关键设计决策

| 决策 | 方案 | 理由 |
|------|------|------|
| 数据库 | SQLite 单文件 | 与 stock_trade/quant 一致，备份简单 |
| 时间源优先级 | EXIF > mtime > ctime | EXIF 是拍摄时间真源，mtime 会被传输改写 |
| Hash 策略 | SHA256 + pHash | 精确 + 感知去重 |
| 时间戳格式 | ISO-8601 字符串 | SQLite 字典序 = 时序，跨端一致 |
| junction 防护 | 名字黑名单 + 深度 cap | v2 经验，不用 ctypes |

## 已知坑位

- Windows junction 递归（已防护）
- CLI 中文 / emoji 输出 → `sys.stdout.reconfigure(encoding='utf-8')`
- bat 必须 CRLF 行尾
- iPhone 首连 Windows 需点"信任这台电脑"
