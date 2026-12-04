# fyp-stock-workbench

zee · 股票量价与风险观察台 | Stock price, volume and risk workbench

[每周收盘核验运行记录](https://github.com/andrew670005/fyp-stock-workbench/actions/workflows/weekly-close.yml)

GitHub Actions 计划在每周五北京时间 16:00 检查 600895、600036、601318、000001、000333、002594、300750。两家供应商各自返回全部七只股票后，程序核对证券身份、量额单位及沪深各自的交易日。源更新时间均须达到当天 15:30，五项原价须逐字段相同，成交量差最多 100 股，成交额差最多 10,000 元。

公开运行记录展示核验状态。查看运行中 **Verify weekly close** 步骤的最后一行：`verified` 表示当周五七股全部通过；`holiday` 表示沪深均休市；`outside_window` 表示执行时间在周五收盘核验窗口以外。供应商不可用、核验被拒、冷却、运行历史不可读或日历超出认证范围都会使步骤失败。本版沪深日历截至 2026-12-31。实际启动时间取决于 GitHub 调度。

推送相关代码时只执行合成数据测试。真实响应仅在云端临时目录内复核，作业结束后保留公开状态。真实行情及包含行情的体验包等待分发许可。
