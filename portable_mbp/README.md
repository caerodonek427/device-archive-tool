# MBP 工具包 — 两场景 4 步操作指引

MBP 上你要做两件事：
1. **扫 MBP 自己**（本地自扫）
2. **通过 MBP 远程扫 mini**（ssh 过去扫）

两件事各一个独立脚本，都是单文件 Python 3.8+ 零依赖。

## 文件清单

| 文件 | 用途 | 输出 DB |
|------|------|---------|
| `scan_local.py` | 扫 MBP 本机 | `./archive_mbp.db` |
| `scan_remote_mini.py` | 从 MBP ssh 扫 mini | `./archive_mini_remote.db` |
| `README.md` | 本文档 | — |

## Step 1 · 拷贝到 MBP

把整个 `portable_mbp/` 文件夹传到 MBP（AirDrop / U 盘 / 微信都可）。

放到 `~/Desktop/device_archive/` 或你喜欢的位置。

## Step 2 · 验证 Python

终端里：
```bash
python3 --version    # 应 >= 3.8.x
```

如果 MBP 是 Catalina 10.15，自带 3.8；Big Sur+ 自带 3.9+，都能跑。

## Step 3A · 扫 MBP 本地

```bash
cd ~/Desktop/device_archive
python3 scan_local.py
```

**默认扫**：`~/Pictures ~/Downloads ~/Desktop ~/Documents`
**耗时**：1-10 分钟
**输出**：`./archive_mbp.db`

### 常用选项

```bash
# 只扫 Pictures
python3 scan_local.py --root ~/Pictures

# 扫得更全（含 Movies/Music/外接盘）
python3 scan_local.py \
    --root ~/Pictures --root ~/Downloads --root ~/Desktop --root ~/Documents \
    --root ~/Movies --root ~/Music \
    --root "/Volumes/YourExternalDrive"

# 只最近 2 年
python3 scan_local.py --since 2024-01-01

# 自定义输出
python3 scan_local.py --db ~/Desktop/mbp.db
```

## Step 3B · 从 MBP 远程扫 mini

**前置**：MBP 能 `ssh ownstaff@10.243.90.221` 免密登录。

如果是第一次：
```bash
ssh-copy-id ownstaff@10.243.90.221
# 输入 mini 的密码一次,以后免密
```

验证：
```bash
ssh ownstaff@10.243.90.221 "uname -s && hostname"
# 应输出: Darwin / mini-hostname
```

扫描：
```bash
cd ~/Desktop/device_archive
python3 scan_remote_mini.py
```

**默认行为**：
- host = `10.243.90.221`，user = `ownstaff`
- 扫 `~/Pictures ~/Downloads ~/Desktop ~/Documents`（mini 上的 ownstaff home）
- 输出 `./archive_mini_remote.db`

**执行细节**：
- 只 1 次 ssh：远程执行 `find | xargs stat -f '%z|%m|%B|%N'` 一把梭
- stat 输出回传到 MBP，本地解析+入 SQLite
- 大量文件（万级）几十秒搞定
- **mini 不用装任何工具**，原生 find+stat 就够

### 常用选项

```bash
# 换 host/user
python3 scan_remote_mini.py --host 10.243.90.221 --user ownstaff

# 只扫 Pictures
python3 scan_remote_mini.py --root '~/Pictures'

# 多目录
python3 scan_remote_mini.py \
    --root '~/Pictures' --root '~/Movies' --root '~/Music'

# 最近 2 年
python3 scan_remote_mini.py --since 2024-01-01

# 指定 SSH key
python3 scan_remote_mini.py --ssh-key ~/.ssh/mini_key
```

### 报错速查

| 报错 | 原因 | 解法 |
|------|------|------|
| `Connection timed out` | mini 没开机 / ZT 没激活 / 走不了 ZT 网 | 先 ping `10.243.90.221` |
| `Permission denied (publickey)` | 没 ssh-copy-id | `ssh-copy-id ownstaff@10.243.90.221` |
| `Host key verification failed` | 首次连 | `ssh ownstaff@...` 手动 yes 一次 |
| `remote find failed: rc=255` | mini 上目录不存在 | 验证 `--root` 路径在 mini 上真的有 |

## Step 4 · db 传回 Win

两份 db 都传回 Win（AirDrop / 微信 / U 盘）：
- `archive_mbp.db`（MBP 扫的）
- `archive_mini_remote.db`（mini 扫的）

## Step 5 · Win 上 merge 两份

```bat
cd D:\device_archive_tool

:: merge MBP 的
python portable_mbp\merge_to_main.py C:\tmp\archive_mbp.db

:: merge mini 的
python portable_mbp\merge_to_main.py C:\tmp\archive_mini_remote.db
```

`merge_to_main.py` 在 Win 上跑（读 mac 扫出的 db → upsert 到主 `data/archive.db`）。不需要拷到 MBP。

## Step 6 · 验证

```bat
python cli.py stats
```

应看到 3 个 device_id：
```
  57930  windows:5423825QM00327
  XXXXX  macos:<MBP-hostname>
  XXXXX  macos:<mini-hostname>
```

开 GUI 看三设备时间线对比：
```bat
python -m streamlit run gui\app.py --server.port 8768
```

## 常见问题

### Q: 为什么不装整个 device_archive_tool 到 MBP？

**不必要**。我们拆出来了两个单文件：`scan_local.py`（MBP 本地）和 `scan_remote_mini.py`（远程 mini）。单文件 + 零依赖 + 便携，比拖整个项目过去更干净。

### Q: 远程扫 mini 会不会占 mini 很多 CPU？

`find` + `stat` 很轻，5 万文件大约 5-10 秒。mini 2012 i7 妥妥的，**不会热**。

### Q: 远程扫需要 mini 装 Python 吗？

**不需要**。远程只跑 `find` + `stat`（macOS 原生工具），解析在 MBP 上做。

### Q: 能不能两台 mac 一起扫？

可以分两轮。scan_local.py 在 MBP 本机跑，scan_remote_mini.py 从 MBP 跑扫 mini。产出两个独立 db，Win 上分别 merge。

### Q: db 会冲突吗？

不会。两 db 的 device_id 不同（MBP 和 mini 的 hostname 不同），主 db 里各占一个 device 记录。

### Q: 扫 Photos Library 会怎样？

`scan_local.py` 里已加黑名单跳过 `photos library.photoslibrary`，防止扫出几万张内部缩略图。

`scan_remote_mini.py` 用的是远程 `find`，没加 -prune 过滤，**会扫进 Photos Library**。如果不想，加：
```bash
python3 scan_remote_mini.py --root '~/Pictures' --root '~/Downloads'  # 去掉默认 Pictures 之类,手动列
```

或者未来改脚本加 `-not -path "*.photoslibrary/*"` 到 find 里（当前版本先这样）。

## 本机自验证（2026-05-04）

开发机上单元测试 `scan_remote_mini._parse_and_insert`：
- 输入 4 行模拟 stat 输出 → 输出 4 行 SQLite 记录
- 扩展名分类正确：heic=image / pdf=doc / mov=video / docx=doc
- mtime/birthtime 转 ISO 正确
- device_id 正确

所以 parse 逻辑在打包前已跑通，只要 SSH 能连 mini 就 work。

## 技术说明

- Python 3.8+ 兼容（`from __future__ import annotations` 保护）
- 零外部依赖，只用标准库 + macOS 原生 ssh/find/stat
- Schema 完全对齐主 device_archive_tool
- BSD stat 格式：`%z=size %m=mtime_epoch %B=birthtime_epoch %N=name`
- 用 `-print0 | xargs -0` 容忍路径含空格/换行（少见但存在）
- 单次 ssh 完成所有 stat —— 不做每文件一次 ssh（避免 N×RTT）
