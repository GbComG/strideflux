-- 在系统 MySQL（127.0.0.1:3306）上，用你自己的 root 账号执行一次即可。
-- 作用：建库 + 建 RunnerData 专用应用账号（最小权限：只拥有这两个库）。
-- 执行方式（任选）：
--   mysql -h 127.0.0.1 -P 3306 -u root -p < scripts/grant_system_mysql.sql
--   或粘贴进 Navicat / MySQL Workbench 的查询窗口
-- 说明：密码请自行替换；如不想建专用账号，也可直接把 root 的可用密码交给项目维护者。

CREATE DATABASE IF NOT EXISTS `runnerdata`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
CREATE DATABASE IF NOT EXISTS `runnerdata_test`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;

CREATE USER IF NOT EXISTS 'runnerdata'@'localhost' IDENTIFIED BY 'RunnerData_Dev_2026';
CREATE USER IF NOT EXISTS 'runnerdata'@'127.0.0.1' IDENTIFIED BY 'RunnerData_Dev_2026';

GRANT ALL PRIVILEGES ON `runnerdata`.* TO 'runnerdata'@'localhost';
GRANT ALL PRIVILEGES ON `runnerdata_test`.* TO 'runnerdata'@'localhost';
GRANT ALL PRIVILEGES ON `runnerdata`.* TO 'runnerdata'@'127.0.0.1';
GRANT ALL PRIVILEGES ON `runnerdata_test`.* TO 'runnerdata'@'127.0.0.1';

FLUSH PRIVILEGES;

-- 验证：应能看到 runnerdata 与 runnerdata_test
SHOW DATABASES;
