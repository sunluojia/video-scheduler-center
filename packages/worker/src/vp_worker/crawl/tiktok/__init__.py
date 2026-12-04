"""TikTok 网页端：签名、页面解析、选片、HTTP 接口和浏览器里的读取。

这个包只认识 TikTok 站点，不管线路、身份和任务；失败用 errors 里的类型报告，由调用方决定
怎么处理线路和身份。各子模块直接导入：signing、pages、works 是纯计算，http、clients 用 curl_cffi，
browser 用 patchright。
"""
