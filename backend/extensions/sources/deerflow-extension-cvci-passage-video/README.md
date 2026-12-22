# CVCI 过车记录与视频卡片

部署安装的扩展，仅将可信 `cvci_query_passages` 和
`cvci_preview_passage_video` 结果转换为记录卡片。查询读取 CVCI 中已同步的
ICC 记录；省略时间时使用北京时间当天。地点、车牌按包含关系匹配，结果按
抓拍时间及本地 ID 倒序分页。序号仅用于当前列表展示，不是记录 ID。

包通过现有 extensions 依赖组安装，运行环境需启用 CVCI SSO 和部署所有的
`cvci` MCP 服务。在操作方的 `config.yaml` 中增加：

```yaml
plugins:
  - name: cvci-passage-video
    package: deerflow-extension-cvci-passage-video
    use: deerflow_extension_cvci_passage_video:install
    enabled: true
    config:
      enabled: true
```

沿用项目扩展安装命令安装本目录后重启 Gateway。需要支持
`toolResultCards` 的同版前端及扩展 API 0.2.11 的显式工具结果投影。此包不保存凭证、不增加数据库、不在模型工具
中查询 ICC 录像。关闭扩展只停用卡片，不修改既有设备视频和抓拍图片能力。

点击“查看视频”后，前端通过 host 的当前线程 POST 能力请求
`/api/threads/{threadId}/passage-videos/{cardId}`。Gateway 校验当前会话、线程
所有者和服务端保存的卡片引用，再以当前 CVCI 委托身份调用 MCP 专用代理；
CVCI 重新校验租户、查询权限及记录数据范围，复用现有 ICC 回放服务。
播放地址只进入本次浏览器响应，不进入模型、消息历史或日志。

录像窗口为抓拍前后各 20 秒；不同录像文件分别播放并自动衔接，缺失区间
明确提示。关闭弹窗、切换线程或销毁卡片会取消请求并释放 HLS。重新打开
重新获取短时地址。媒体服务必须能被用户浏览器访问，HTTPS 页面也必须使用
HTTPS 媒体源。此能力不触发抓拍同步。

验证入口：`backend/tests/test_cvci_passage_video.py`、前端 tool-result-cards
及 cvci-passage-video 定向测试。

录像在弹窗内循环播放。单段复用当前播放器，多段按顺序播放后回到首段。关闭窗口后停止播放。

弹窗在“重新获取视频”右侧提供“下载录像”；跨文件时为“下载当前片段”。
下载固定点击时的片段索引和起止时间，走当前线程的
`POST /api/threads/{threadId}/passage-video-downloads/{cardId}`，不直接读取播放 URL。
请求仅包含 `segmentIndex`、`expectedStartTime` 和 `expectedEndTime`；业务端重新
检查权限和录像边界，变化时提示重新获取。旧管理端不传预期边界的调用仍兼容。

成功保存完整 MP4，单段上限 64 MiB；不合并或打包。下载期间播放继续，关闭
或销毁卡片会取消下载并释放临时 Blob 地址。下载代理识别 HTTP 200 的业务
JSON 错误，不会将错误信息保存为 MP4。下载独立等待上限 180 秒，原播放
超时保持不变。下载回归见 `backend/tests/test_cvci_passage_video_download.py`。
