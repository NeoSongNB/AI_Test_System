# Python SDK 打包与发布

SDK 包名为 `project-b-agent-sdk`，导入路径为 `project_b_agent_sdk`。版本由 `pyproject.toml` 管理，当前是 `0.1.0`。HTTP 协议版本 `"1"` 独立演进。现有字段语义或幂等契约发生不兼容变化时升级协议版本。

在 `sdk/python/` 下运行。使用新的输出目录或确认上传文件只包含当前版本。

```powershell
python -m pip install build twine
python -m pip install .
python -m unittest discover -s tests -v
python -m build
python -m twine check dist/project_b_agent_sdk-0.1.0*
```

`python -m build` 生成 `py3-none-any` wheel 和源码包。将 wheel 装入独立环境，并从仓库外验证导入与元数据。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install .\dist\project_b_agent_sdk-0.1.0-py3-none-any.whl
.\.venv\Scripts\python.exe -c "from importlib.metadata import version; from project_b_agent_sdk import Client; print(version('project-b-agent-sdk'))"
```

发布时先确认目标仓库和版本。通过发布工作流的可信发布或 Twine 凭据配置传入授权，凭据保存在发布环境。需要先试发时使用 TestPyPI，正式发布使用默认 PyPI 地址。

```powershell
python -m twine upload --repository testpypi dist/project_b_agent_sdk-0.1.0*
python -m twine upload dist/project_b_agent_sdk-0.1.0*
```

上传后，在独立环境使用 `python -m pip install project-b-agent-sdk==0.1.0` 验证 PyPI 提供的版本，再运行 SDK 文档中的 Mock 示例。
