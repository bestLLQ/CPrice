Vendored from 6.3.0 SDK `sk_mint/` for CPrice first-run device provisioning.

`mint()` sends one empty-records `/call` request and returns a brand-new SK.
Requires `unicorn` (already in requirements.txt) and the bundled `assets/`.
SK 属于敏感凭据：运行时只写入用户数据目录 device_profile.json，不要提交到 Git。
