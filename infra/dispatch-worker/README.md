# GET UP 外部定时触发（Cloudflare Worker）

GitHub Actions 自带的 `schedule` 在高负载时会延迟数小时（本仓库实测每天晚 5~7 小时）。
这个 Worker 用 Cloudflare 的 Cron Trigger 每天按时调 GitHub API 的 `workflow_dispatch`
接口，让 `get_up.yml` 准点跑起来。

## 原理

```text
Cloudflare Cron Trigger（每天 02:10 UTC / 北京时间 10:10）
        │
        ▼
Worker scheduled()
        │ POST /repos/{owner}/{repo}/actions/workflows/get_up.yml/dispatches
        ▼
GitHub Actions 创建 GET UP 运行（等同在 Actions 页面点 Run workflow）
```

## 一、创建 GitHub Token

用 fine-grained PAT：

1. GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token
2. Repository access 选 Only select repositories，只勾这个仓库（2027）
3. Repository permissions → **Actions: Read and write**
4. 生成后复制（只显示一次）

也可用 classic token，勾 `repo` + `workflow` 两个 scope。

## 二、部署 Worker

```bash
cd infra/dispatch-worker
npx wrangler login                        # 浏览器授权 Cloudflare（本机已登录可跳过）
npx wrangler secret put GITHUB_TOKEN      # 粘贴上一步的 token
npx wrangler deploy
```

`wrangler.toml` 里已经配好 Cron Trigger（每天 02:10 UTC）和
`GITHUB_OWNER` / `GITHUB_REPO` / `GITHUB_REF` / `WORKFLOW_FILE`。

## 三、验证

给 Worker 加一个 `DISPATCH_KEY` secret 后，直接 HTTP 触发一次：

```bash
npx wrangler secret put DISPATCH_KEY    # 随便一个随机字符串
curl -X POST "https://moning-get-up-dispatch.<你的子域>.workers.dev/dispatch" \
  -H "X-Dispatch-Key: <DISPATCH_KEY>"
# 返回 {"ok":true,"status":204} 后，GitHub Actions 里应该马上出现一条 GET UP 运行
```

看日志：`npx wrangler tail`（或 Cloudflare 控制台 → Workers → moning-get-up-dispatch → Logs）。

本地调试：

```bash
# 在 worker 目录建 .dev.vars（不要提交）：GITHUB_TOKEN=...  DISPATCH_KEY=...
npx wrangler dev --test-scheduled
curl "http://localhost:8787/__scheduled?cron=10+2+*+*+*"
```

单元测试：

```bash
npm test
```

## 四、切换完成后

验证成功一次后，把 `.github/workflows/get_up.yml` 里的 `schedule:` 段删掉，避免和 Worker 重复触发。

## 备选：cron-job.org（不写代码）

不想用 Cloudflare 的话，可以直接在 cron-job.org 建一个 HTTP 任务：

- URL：`https://api.github.com/repos/<owner>/2027/actions/workflows/get_up.yml/dispatches`
- 方法：`POST`
- Body：`{"ref":"main"}`
- Headers：
  - `Authorization: Bearer <PAT>`
  - `Accept: application/vnd.github+json`
  - `Content-Type: application/json`
  - `User-Agent: cron-job-org-dispatch`
- 时间：每天 10:10（时区选 Asia/Shanghai）

注意：token 会存在 cron-job.org 那边；Cloudflare Worker 把 token 存在 Cloudflare secret 里，更安全一些。

## 清理

```bash
npx wrangler delete
```
