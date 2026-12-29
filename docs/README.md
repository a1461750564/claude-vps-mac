# 文档导航

[项目首页](../README.md) · [配置模板](../examples/README.md) · [更新日志](../CHANGELOG.md)

**v2.0.0**　[自动识别安装](deploy.md#自动识别安装方式) · [断线后继续工作](operations.md#断线后继续工作) · [容量采样](operations.md#多会话与容量) · [设备管理](operations.md#设备管理) · [切换 VPS](operations.md#切换-vps) · [升级与回退](operations.md#v200-升级与回退)

## 第一次部署

从[部署指南](deploy.md)开始。配置两端时，按下面的顺序打开对应章节。使用向导时只做准备部分，等向导提示再登录 Claude。

| 顺序 | 在哪里 | 完成标志 |
| --- | --- | --- |
| 1 | [Mac 登录环境](setup-mac.md#1-私网与远程登录) | [动态目录沙箱](setup-mac.md#动态目录沙箱)和工具路径就绪，回连使用启动账号 |
| 2 | [VPS 系统](setup-vps.md#1-系统与网络前提)和[普通账号](setup-vps.md#2-普通账号与官方订阅登录) | 确认实际出口、时区、语言、时间同步和挂载条件，已有普通账号 `claude` |
| 3 | Mac 上的[管理 SSH](setup-mac.md#3-mac-到-vps-的管理入口)和[日常 SSH](setup-mac.md#日常-ssh-入口) | 从 Mac 经 Tailscale 能分别登录管理账号和 `claude` |
| 4 | [VPS 回连](setup-vps.md#4-vps-到-mac-的-ssh)与 [Mac 授权](setup-mac.md#2-授权-vps-公钥) | 已核对主机公钥、回连账号和 `mac-project` 别名 |
| 5 | [Mac 部署向导](deploy.md#自动识别安装方式) | 先预览，再确认安装，完成官方登录和基础体检 |
| 6 | [临时项目验收](operations.md#首次验收) | 验证实际文件改动和命令所在主机，再开始使用自己的项目 |

已有本机 `claude` 时，先看[入口共存](setup-mac.md#与本机原生-cli-共存)。需要逐项手工配置时，走[分步安装](deploy.md#分步安装)。

## 已经装好

| 想做什么 | 去哪里看 |
| --- | --- |
| 多台 Mac 共用一台 VPS | [接入第二台](deploy.md#接入第二台-mac) · [继续增加设备](deploy.md#接入更多-mac) · [多机验收与回退](operations.md#多机验收与回退) |
| 开始、续接、退出或查看多个会话 | [日常使用](operations.md#日常使用) · [多会话与容量](operations.md#多会话与容量) |
| 调整中文状态栏、权限、遥测和压缩窗口 | [状态栏](operations.md#中文状态栏) · [CLI 设置与全局规则](setup-vps.md#5-cli-设置与全局规则) |
| 连接不上、项目打不开、命令跑错主机 | [诊断顺序](operations.md#诊断顺序) · [故障处理](operations.md#故障处理) |
| Claude Code 自动更新了 | [CLI 更新后复检](operations.md#cli-更新后复检) |
| 更新本项目的启动器和 VPS 脚本 | [升级部署](operations.md#升级部署) · [维护命令与中断恢复](operations.md#维护命令) |
| 恢复旧版本或撤除部署 | [定点回退](operations.md#定点回退) · [完整撤除](operations.md#完整撤除桥接部署) |

## 理解实现与验证结果

- [架构与组件](architecture.md)说明两端如何连接、每个工具在哪里执行、脚本安装到哪里。
- [部署经验与测量](deployment-experience.md)记录启动、搜索和编辑的耗时及其测试条件。
- [验证记录](validation.md)区分本地测试、已有设备升级、新设备验收和历史实测。
