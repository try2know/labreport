# 参与贡献

欢迎 issue / PR。这个项目很小，保持简单直接即可。

## 本地开发

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\Activate.ps1
python -m pip install -U pip
pip install -e ".[dev]"
python -m unittest discover -s tests -v
```

生成示例：

```bash
python examples/demo/make_figures.py
python -m labreport build examples/demo/report.toml
```

如果修改了封面生成逻辑，重新生成仓库里的模板：

```bash
python scripts/make_template.py
```

如果修改了 `docs/` 中的预览图，请从最新示例重新渲染；不要把临时生成物（`examples/demo/report.docx/pdf`、`.labreport-test-*`）提交进 git。

## 约定

- 保持核心依赖只有 `python-docx` 和 `Pillow`；YAML、pytest 等放在可选依赖中。
- 不要提交学校校徽、学校模板、真实姓名 / 学号 / 完整课程报告等未经授权的内容。
- 新增内容块类型时，同时更新 `docs/spec.md`、`docs/api.md`、README 的特性表，并补充测试。
- 修改样式默认值或封面页脚时，请分别用 Word 和 LibreOffice 至少检查一次渲染结果；页脚 `titlePg` / 页码问题容易只在某一渲染器中暴露。
- 新功能请附带最小单元测试；修 bug 请加回归测试。

## 提交 PR 前

```bash
python -m unittest discover -s tests -v
python -m labreport --version
```

在 PR 描述里写清楚改动动机、影响的命令 / API 以及验证方式即可。
