# UEM-Feiyue

由同学共同维护的应急管理大学考研、留学、就业和考公考编经历分享站。本仓库（Source）是唯一的源码与构建入口；生成的静态文件由 GitHub Actions 发布到 [UEM-Feiyue.github.io](https://github.com/UEM-Feiyue/UEM-Feiyue.github.io)，由 [GitHub Pages](https://uem-feiyue.github.io/) 直接部署。请勿直接编辑发布仓库或提交 `_site/` 到本仓库。

## 网站功能

- **经历分享**：覆盖考研、留学、就业、考公考编四个方向，支持按分类和毕业届次筛选。分类与投稿字段由 `data/schema.json` 统一定义。
- **站内搜索**：构建时生成 Pagefind 静态索引，支持文章正文全文检索。
- **社区投稿**：Cloudflare Worker 校验投稿并创建公开 Source Issue；维护者以 **Close as completed** 审核后自动写入 Markdown 并触发发布。
- **阅读体验**：支持浅色、深色与跟随系统主题、移动端导航、文章目录和减少动态效果设置。

网站采用原创「应急蓝」视觉配色（非校方确认的标准色值）。演示文章带有明确「演示」标记，不代表真实投稿。

## 本地开发与验证

需要 Python 3.10+（Windows 可用 `py -3` 替代 `python`）；Worker 测试需要 Node.js 22+。在仓库根目录运行：

```sh
python preview.py                  # 启动本地预览（http://127.0.0.1:8765/）
python preview.py --build-only     # 仅验证并构建静态产物到 _site/
python -m unittest discover -s tests -t . -p 'test_*.py' -v
node --test tests/worker.test.mjs
python -m pip install -r requirements-dev.txt
python -m playwright install chromium webkit
python tests/browser_smoke.py      # 界面与交互回归检查
```

首次运行 `preview.py` 会按需安装基础构建依赖到 `.venv/`；浏览器回归测试需要额外安装 `requirements-dev.txt` 与 Playwright 浏览器。

## 构建、发布与元数据

- **静态构建与发布**：`main` 更新后，`deploy.yml` 运行测试、生成 `_site/`，并在静态文件实际变化时通过 `UEM Feiyue Automation` GitHub App 推送到发布仓库 `main`。发布仓库的 `README.md` 由 [PUBLISHED_README.md](PUBLISHED_README.md) 生成，`build-info.json` 记录对应源码提交与构建运行。
- **投稿审核**：Worker 使用短期 Issues token 创建待审核 Source Issue；对应方向审核 Team 成员或组织 Owner 执行 **Close as completed** 后，`publish-completed-submission.yml` 验证签名并写入 `content/community/`。不要把 App 私钥、Worker 凭据或 Turnstile 密钥提交进仓库。
- **SEO 与分享元数据**：`index.html` 的 canonical 与 `og:image` 是公开域名和默认分享图的唯一来源。`scripts/site_metadata.py` 在构建时统一生成各页 canonical、Open Graph、Twitter Card、`sitemap.xml` 与 `robots.txt` 并校验一致性。

## 文档与参与

- [content/README.md](content/README.md)：文章格式、演示库与 Markdown 渲染约定
- [worker/README.md](worker/README.md)：投稿 Worker 部署、安全配置与审核流程
- [PUBLISHED_README.md](PUBLISHED_README.md)：发布仓库 README 来源

欢迎通过 [Issues](https://github.com/UEM-Feiyue/UEM-Feiyue/issues) 反馈资料问题，或通过 [Pull Requests](https://github.com/UEM-Feiyue/UEM-Feiyue/pulls) 参与共建。
