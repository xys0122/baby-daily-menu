# 宝宝每日菜单

每天北京时间 14:00，GitHub Actions 生成第二天的早餐、午餐、下午加餐和晚餐，发布网页，再通过微信公众平台接口测试号给家人发一张菜单卡片。点开卡片可以看食材、分量、买菜清单和每道菜的做法。GitHub 的定时任务可能延迟。

## 家人怎么用

1. 用普通微信扫描测试号后台的「测试号二维码」并关注。这个二维码用于接收菜单，后台的登录二维码供管理员使用。
2. 收到菜单后，在微信里点卡片打开网页。买菜时可以逐项打勾，做饭时展开对应菜谱。朗读功能取决于手机和浏览器是否支持。
3. 家人新关注后，可以手动运行一次工作流补发当期菜单。

## 部署

1. 将项目上传到 GitHub 仓库，默认分支使用 main。
2. 在仓库的 Settings → Pages → Build and deployment 中选择 GitHub Actions。工作流发布 docs 目录，并在网页发布成功后发送微信。
3. 打开 Settings → Secrets and variables → Actions，添加以下 Repository secrets。凭据只填在 Secrets 中。

   | 名称 | 内容 |
   | --- | --- |
   | WECHAT_APP_ID | 微信测试号的 appID |
   | WECHAT_APP_SECRET | 微信测试号的 appsecret |
   | WECHAT_TEMPLATE_ID | 菜单消息模板的 ID |
   | MENU_WEB_URL | 菜单网页的 HTTPS 网址，省略时使用工作流获取的 Pages 网址 |
   | WECHAT_OPENIDS | 可选，限定收件人时填入 OpenID，以英文逗号隔开。留空会向当前全部关注者发送 |

4. 在微信测试号后台配置模板，字段名称需与下面一致。

   ```text
   明日日期：{{date.DATA}}
   营养早饭：{{breakfast.DATA}}
   主力午饭：{{lunch.DATA}}
   下午加餐：{{snack.DATA}}
   均衡晚饭：{{dinner.DATA}}
   ```
5. 在 Actions → 每日自动生成宝宝菜单并推送到微信 → Run workflow 运行。首次可取消勾选「发布网页后发送微信」，检查网页，再勾选测试微信。工作流文件已声明写入菜单历史和发布 Pages 所需权限。

## 日常维护

- 修改菜谱编辑 recipes_db.py，修改作息编辑 config.json。调整推送时刻还需修改 .github/workflows/daily_push.yml 里的 UTC 排程。
- 在本机运行 `python3 generate_menu.py --no-push` 可生成预览，打开 docs/index.html 即可查看。此命令会更新本机排菜历史与网页文件。
- 在 Actions 运行记录中可查看微信接口接受的消息数量。手机收件和卡片打开效果可以在家人的微信上确认。
