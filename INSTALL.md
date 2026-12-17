# dsh-memory 安装说明（给 AI 看的版本）

> 这份文档是写给**对方的 AI 助手**的。人只需要把整个包丢给它，说一句「照 INSTALL.md 装」。

## 这是什么

一个 DeepSeek Harness（dsh）插件，给助手加长期记忆：6 个工具 + 长对话自动召回（含深挖与可选注意力层）。
后端是一个 **Python CLI**（只用标准库，**不需要 Flask / pip install**），不起端口、不常驻进程。

## 前提

1. 已经装好 `dsh`，并且知道 profile 目录（通常 `~/.dsh/profiles/<名字>`）。
2. 有 `python3`（3.8+）。没有就先装：
   - Ubuntu/Debian：`apt install python3`
   - macOS：`brew install python3`

## 安装（三条命令）

```sh
mkdir -p /tmp/dsh-memory
tar xzf dsh-memory-*.tgz -C /tmp/dsh-memory --strip-components=1   # 用通配，别抄死版本号
cd /tmp/dsh-memory
sh install.sh                      # 自动找 profile；也可以 sh install.sh /path/to/profile
```

脚本会做四件事，全部幂等：

1. 把 tarball 复制进 profile 目录；
2. 解包到 `profile/node_modules/dsh-memory`；
3. 往 `package.json` 的 `dependencies` 和 `dsh.profile.bundles` 各加一条；
4. 跑一次 CLI 自检。

## 重启并验证

**必须重启 dsh**（插件在启动时加载）。

重启后让助手做这三件事：

1. 调 `memory_stats` —— 应返回「共 0 条」而不是报错；
2. 调 `memory_save` 写一条测试记忆；
3. 调 `memory_recall` 检索出来，再调 `memory_forget` 删掉。

三条都通，就是装好了。

也可以直接看自检文件：

- Android：`/sdcard/.dsh-phone/plugin-loaded-memory.txt`
- 其它：`~/.dsh/memory/plugin-loaded-memory.txt`

里面应该有 `registered=6/6`。

## 常见问题

| 现象 | 原因 | 处理 |
|---|---|---|
| 工具没出现 | 没重启 dsh | 重启 |
| 工具没出现 | `bundles` 里没加 `dsh-memory` | 手动加，重启 |
| 调用报 `调用 python3 失败` | 没有 python3 | 装 python3 |
| 调用报 `记忆 CLI 没有输出` | CLI 路径不对 | 设 `DSH_MEMORY_CLI=/绝对路径/memory.py` |
| 自动召回太吵 | 不需要 | `DSH_MEMORY_AUTO=0` 关长期记忆自动召回；`DSH_MEMORY_ATTENTION=0` 关注意力层 |
| deep 报错「找不到拆问链脚本」 | `拆问链.py` 不在 `memory.py` 同目录 | 放到同目录，或设 `DSH_MEMORY_CHAIN_PY=/绝对路径/拆问链.py` |
| 注意力层没出现 | `attention/` 里没数据 | 按 `attention/要改的地方.md` 建数据，或设 `DSH_MEMORY_ATTENTION_DIR` |

## 数据在哪

- Android：`/sdcard/dsh/memory/memory_db.json`
- 其它：`~/.dsh/memory/memory_db.json`

用环境变量 `DSH_MEMORY_DB` 可以改。**这是纯 JSON，可以直接看、直接备份。**

注意力层的向量数据默认放在插件目录的 `attention/`（也可用
`DSH_MEMORY_ATTENTION_DIR` 指到别处）；`铺.md` 会落在那同一目录。

## 卸载

```sh
sh uninstall.sh
```

只会移除插件和配置项，**记忆库文件不会动**。

## 边界（重要）

- 这个插件**不调用任何模型**，所有抽词/归一化由助手自己完成；
- 因此它**不需要 API Key**；
- 记忆是**明文 JSON**：Android 上放在共享存储，同一台设备上的其它 App 也能读到。介意的话用 `DSH_MEMORY_DB` 挪到私有目录。
