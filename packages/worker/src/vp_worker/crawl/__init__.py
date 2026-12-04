"""crawl 角色：读达人主页和作品列表（crawl），重新读作品页换媒体票据（resolve），
以及常驻后台的身份池。

浏览器（patchright）和 Chrome TLS 的 HTTP 客户端（curl_cffi）只在这个包里用，属于 vp-worker 的
crawl 可选依赖；角色表按需加载 role 模块，没开 crawl 角色的节点不装也能跑。
包本身不导入它们，所以 video-probe 离线核对签名时也用不着。
"""
