# 11: 发版 v0.1.0 和 v0.2.0

**What to build:** 给已经发布的那个提交（“First public version”）打上 `v0.1.0` tag。等 01 到 10 都合并进 main 之后，给那时的提交打上 `v0.2.0` tag。两个版本都在 GitHub 上建 Release，说明直接用更新记录里对应版本的内容。这样，工单 09 的更新检查就有真实的 Release 可以读取。

推送 tag 和创建 Release 都会对外公开，所以必须由用户确认后才执行。

**Blocked by:** 10

**Status:** ready-for-human

- [ ] `v0.1.0` 指向原来的首个公开提交
- [ ] `v0.2.0` 指向包含 01 到 10 全部改动的 main 提交
- [ ] 两个 Release 都已创建，说明和更新记录一致
- [ ] 用 v0.1.0 的代码打开设置页的“立即检查”，能看到 v0.2.0 的提示
