# 发布在线安装包

仓库首页的两个一键命令从 `dpifox/easytier-panel` 的最新正式版下载独立脚本。脚本再通过 GitHub 的 `releases/latest` 接口选择同一仓库的正式发行包，核对下载地址、大小、SHA-256 和包内版本。只更新 `main` 不会切换在线版本。新 Release 漏传独立脚本，会导致对应的一键链接返回 404。

## 发布 v1.2.0

1. 将新版 ZIP 解压到独立目录。将解压出的 `easytier-panel-v1.2.0/` **里面的内容**合到仓库根目录，保留原仓库的 `.git`、`.gitignore`、`.gitattributes` 和其他自定义文件。提交前核对差异，尤其是 `bundle/catalog.json` 及其引用的三个文件。不要提交运行中的 `data/`、密钥或生成的 `dist/`。旧版哈希命名的包不再参与打包。
2. 在 [Releases](https://github.com/dpifox/easytier-panel/releases) 为该提交新建 **v1.2.0** 草稿，保留已有的历史版本。核对下表附件，使用同一批文件，名称保持不变。独立脚本可从 ZIP 内的顶层目录直接取出。
3. 上传完成后发布为正式版，设为 **Latest**，不要勾选预发布。确认首页两个链接都指向这次发布。
4. 使用下面的发布后检查核对 GitHub 返回的实际附件。然后用一台测试主机验证安装或升级。

| Release 附件 | 作用 |
| --- | --- |
| `easytier-panel-v1.2.0.zip` | 完整程序和内置 Agent。GitHub 自动生成的 Source code 不会被在线入口选中。 |
| `install-online.sh` | 一键安装入口，单独上传 |
| `upgrade-online.sh` | 一键升级入口，单独上传 |
| `SHA256SUMS` | 配套校验清单，建议上传。在线脚本直接核对 GitHub 返回的摘要。 |

### 使用已经打好的附件

若使用 easytier-panel-v1.2.0-release-assets.zip，请先解压，只上传其中的四个文件。将以上四个文件放在同一目录。若浏览器自动改名，先复原文件名。进入该目录运行以下命令，在独立空目录内解压并校验。请使用这一批的 ZIP 和清单，避免混入同名旧文件。

```bash
sha256sum -c SHA256SUMS
unzip easytier-panel-v1.2.0.zip
cd easytier-panel-v1.2.0
python3 scripts/check-release.py ..
```

发布后，在上一步的解压目录内执行以下命令。它只读取发布信息并下载两份脚本作比对，不执行在线脚本，不改动面板。

```bash
python3 scripts/check-release.py .. --latest
```

### 自行重新打包

源文件发生变化时，使用新的完整构建结果。Linux 构建主机需要 Bash、Python 3.11+、zip、tar、sha256sum，完整回归另需 Node.js 18+。在源码根目录运行以下命令。

```bash
bash scripts/test.sh
bash scripts/package-release.sh --zip-only
python3 scripts/check-release.py
```

打包脚本从 `scripts/release_manager.py` 和 `scripts/build-online.py` 重新生成两个独立入口，按清单复制 Agent 包，然后解包检查产物。只上传 `dist/release/SHA256SUMS` 和其中列出的文件。省略 `--zip-only` 会额外生成 tar.gz。若同时发布两种格式，在线入口优先选择 ZIP。重复打包可能改变压缩包摘要，请勿将另一批的清单与新的压缩包混用。发布后在源码根目录运行 `python3 scripts/check-release.py --latest`。

## 排查

- **仍显示旧版**。检查最新正式版的标签和附件，确认没有停留在草稿或预发布。若 API 已更新但脚本链接暂未更新，稍后重新核对。在线升级跳过同版和较低版本。
- **缺少摘要、文件大小不符、缺少模块或版本不符**。保留原面板和备份，检查是否混用了不同版本的文件或上传了自动生成的源码包。不要关闭校验。
- **GitHub 限流或无法访问**。使用已核对的本地 ZIP，按照[升级说明](UPGRADE-v1.2.0.md)操作。安装器日志在原面板目录的 `data/panel.log`。
- **同版本的早期本地包**。已有 v1.2.0 时，若需要本次更新的安装管理文件，请用本地升级方式覆盖程序文件。不要修改 VERSION 强制触发升级。
