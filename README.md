# web-to-llm

**把网页清洗成适合大模型阅读的 Markdown / JSON**：自动去掉脚本、样式、导航、页脚、表单，保留标题、列表、链接、代码块、表格和图片，并把相对链接补全为绝对地址。零第三方依赖，单文件即用。

> 参考高热度方向：AI 爬虫 / 网页转 Markdown 类项目（如 `firecrawl`、`crawl4ai` 等）热度长期在 8 万–20 万+ Star，是 RAG 与 Agent 获取网页上下文的基础设施。

## 特性

- **正文净化**：跳过 `<script>/<style>/<nav>/<header>/<footer>/<aside>/<form>/<button>` 等噪音标签
- **结构保留**：`h1–h6`、段落、`ul/ol/li`、引用、`pre/code`、`table`、`img` 全部转成整洁 Markdown
- **链接补全**：基于页面 URL 把相对链接、图片地址解析成绝对 URL，并输出链接列表
- **分块与 token 估算**：按段落边界切块，方便塞进上下文窗口
- **本地文件 & URL 两种输入**，输出 Markdown 或 JSON
- **只用标准库**：`html.parser` + `urllib`

## 快速开始

```bash
# 抓取网页并输出 Markdown
python web_to_llm.py https://example.com/article

# 输出 JSON（title / markdown / links / headings / chars / tokens_est）
python web_to_llm.py https://example.com/article --json

# 按 4000 字符分块（JSON 里多出 chunks / chunk_count 字段）
python web_to_llm.py https://example.com/article --json --chunks 4000

# 转换本地保存的 HTML
python web_to_llm.py --file page.html

# 保存到文件
python web_to_llm.py https://example.com/article -o page.md
```

输出示例（节选）：

```markdown
# 示例文章

这是**第一段**，包含一个[相对链接](https://example.com/docs/guide)和`inline_code()`。

## 步骤

- 第一步：打开页面
- 第二步：提取正文
```

## 作为库使用

```python
from web_to_llm import fetch_url, html_to_markdown, split_chunks, estimate_tokens

html, final_url = fetch_url("https://example.com/article")
result = html_to_markdown(html, base_url=final_url)
print(result["title"], result["tokens_est"])
chunks = split_chunks(result["markdown"], max_chars=4000)
```

## 适用场景

- 给 RAG / 知识库准备干净的网页文本
- 给 AI Agent 读取文档、博客、公告
- 批量把离线 HTML 归档转成 Markdown

## 局限与边界

- 只解析静态 HTML，**不执行 JavaScript**；SPA 页面请先用浏览器渲染后保存 HTML 再 `--file`
- 不做反爬绕过、登录、验证码处理；请遵守目标站点 robots.txt 与使用条款
- 表格解析为简单管道表格，复杂合并单元格可能丢失结构

## 测试

```bash
python -m unittest discover -s tests -v
```

## License

MIT