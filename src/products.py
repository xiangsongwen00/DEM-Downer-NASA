from dataclasses import dataclass


@dataclass(frozen=True)
class Product:
    code: str
    label: str
    resolution: str
    description: str
    arcseconds: int = 0
    collection: str = ""
    version: str = ""


PRODUCTS = (
    Product("RTC_HI_RES", "Hi-Res Terrain Corrected", "12.5 米像元",
            "ASF 用 SRTM 等源 DEM 校正 ALOS PALSAR 雷达影像。下载包内地形按景配套，"
            "12.5 米是重采样后的像元间距。按影像采集时间逐像元优先使用较新的有效值。"),
    Product("SRTMGL1", "SRTMGL1 v003", "1 角秒（约 30 米）",
            "奋进号航天飞机于 2000 年用雷达干涉测高；第三版用 ASTER、GMTED2010 或 NED 补洞。"
            "覆盖大致为北纬 60° 至南纬 56° 的陆地。", 1, "SRTMGL1", "003"),
    Product("SRTMGL3", "SRTMGL3 v003", "3 角秒（约 90 米）",
            "由 SRTM 雷达干涉高程生成的较粗网格，第三版融合其他 DEM 填补空洞；覆盖范围与 SRTMGL1 相近。",
            3, "SRTMGL3", "003"),
    Product("NASADEM", "NASADEM HGT v001", "1 角秒（约 30 米）",
            "重处理 2000 年 SRTM 雷达数据，用 ICESat 激光控制点改进定位，并融合 ASTER、ALOS PRISM 等数据填补空洞。"
            "覆盖大致为北纬 60° 至南纬 56° 的陆地。", 1, "NASADEM_HGT", "001"),
)
