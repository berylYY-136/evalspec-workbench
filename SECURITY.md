# 安全说明

EvalSpec 默认只监听 `127.0.0.1`，且没有用户认证。不要把服务直接暴露到公网；若把 `EVALSPEC_HOST` 改为 `0.0.0.0`，上传、配置、执行与写入接口会对可访问该端口的人开放。

## 本地数据

`workspace/project.json`、`workspace/settings.json`、`workspace/target.py`、`workspace/projects/` 与导出的用例均被 `.gitignore` 排除。它们可能包含需求、源码、运行结果与 API 密钥。公开仓库请只提交 `examples/project.example.json` 等脱敏示例。

## 执行边界

- Python 被测入口在独立 Python 子进程中运行，使用 `shell=False`，默认单条超时 120 秒，并剔除 `EVALSPEC_*`、`OPENAI_*` 及名称包含常见密钥词的环境变量。
- 这只是进程隔离，不是容器或操作系统安全沙箱。被测代码仍拥有当前用户对文件、进程与网络的权限。
- CLI、ego Agent、ego 脚本与 HTTP 目标也只应用于你信任的命令、脚本和服务。
- 对不可信代码，请另行放入低权限容器或一次性虚拟机，并限制网络与挂载目录。

## 报告问题

公开仓库建立后，请通过 GitHub Security Advisory 私下报告可能导致密钥泄露、任意代码执行边界扩大或路径逃逸的问题，不要在公开 Issue 中附带真实密钥、私有源码或工作区文件。
