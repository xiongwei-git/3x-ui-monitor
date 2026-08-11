# ThreeXUIMonitor 工作规则

- 开始前读取 `PROJECT_MEMORY.md`、README、相关源码、部署文档和当前 Git/运行状态。
- 项目仅做 3x-ui 只读观测；不得增加远程修改、重启、升级、删除或 VPS 控制能力。
- API Token、完整 IP、通知凭据、配置、部署、端口和数据保留状态均须受保护并实时核验。
- 生产就绪、部署和告警边界需与 VPSOps、ThreeXUIScriptMonitor 和 AlertBridge 区分，不从旧项目记录推断。
