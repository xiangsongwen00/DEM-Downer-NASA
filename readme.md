# ASF 地形 DEM 下载工具

## 使用方法

1. 双击 `dist/ASF-DEM-Downloader.exe`。工具内置从需求所给 GeoPackage 提取的 34 个省级行政区，默认选中四川省和重庆市。
2. 点击列表中的省份切换选中状态，也可使用「川渝」「全选」「清空」按钮。
3. 选择地形产品，点击「查询覆盖」。表格显示覆盖预估、采集年范围或固定版本，以及预计文件数。使用「产品说明」了解分辨率和生产方式，使用「覆盖详情」查看候选数量或查询失败原因。
4. 检查流量与磁盘余量，填写 Earthdata 用户名、密码后点击「下载并拼接」。首次下载时，请授权所选产品使用的 ASF 或 NASA 数据服务。 [Earthdata 下载说明](https://urs.earthdata.nasa.gov/documentation/for_users/data_access)

## 自定义矢量范围

1. 点击「导入矢量」。KML（`.kml`）、Shapefile（`.shp`）、GeoJSON（`.geojson` 或 `.json`）和 GeoPackage（`.gpkg`）使用「选择矢量文件」，File Geodatabase 使用「选择 .gdb 文件夹」。Shapefile 的 `.shx`、`.dbf` 和 `.prj` 应与 `.shp` 放在一起。
2. 选择一个或多个面图层，填写区域名称并点击「确认范围」。所选图层先转换为 WGS84，再合并为一个区域。混合几何图层只使用其中的面。
3. 返回主界面查询覆盖。勾选「按所选范围镶嵌裁剪」时会沿自定义区域的实际边界裁剪，包括面内的洞。取消勾选时保留分景或瓦片及优先顺序清单。点击「省级区划」可切回省份列表。

自定义成果保存在 `out/自定义区域/区域名称-范围标识/`。范围标识由导入的几何生成，同名区域修改边界后会使用不同输出目录，避免误用此前的裁剪成果。

默认输出目录为项目的 `out`，单独复制 EXE 时默认为 EXE 旁的 `out`。「按所选范围镶嵌裁剪」默认开启，省级成果保存在 `out/省份/产品代码_DEM_4326.tif`。关闭此选项时，仅保留原始景幅或瓦片及优先顺序 CSV，仍会临时检查有效像元覆盖。原始分景 TIFF 或从 HGT 转出的瓦片按采集年或产品代码保存在省份子目录。取消任务会清理临时文件。

「跳过已存在 DEM」默认开启，会跳过已有完整成果，或者候选目录相同且没有下载失败的已处理成果。拼接时会复用已下载的瓦片，已填满的栅格块不再读盘检查。点击「取消任务」正常退出时，未遇到跳过景的任务会保存拼接进度，使用同一产品、范围和目录结果可继续。强制结束进程或存在下载失败时，下次仍会复用已下载瓦片，并重新判定较新景能否补齐。取消勾选会重新下载所需瓦片并覆盖同名成果。可点击「保存设置」记住设置。

磁盘预估包含首轮 ZIP、提取和未压缩拼接栅格的空间。实际补洞可能需要额外下载。程序会在下载和解压时继续检查磁盘空间，空间不足时中止。

点击「编辑 INI」打开程序内的设置弹窗，修改并保存账号和路径。也可以直接编辑 `src/config.ini`，再点击「重读配置」。点击「恢复默认」时，程序会读取 INI 中的 `[defaults]`，恢复默认账号、路径及川渝优先选择。

项目的默认密码保存在本地 INI。弹窗中的「将密码写入 INI」控制当前设置是否写入密码。单独复制 EXE 时，如需使用项目的默认密码，随程序复制 `src/config.ini`。替换省界需提供含 EPSG:4326 `china_province` 图层和 `name` 字段的 GeoPackage。

## 数据口径

| 产品 | 网格间距 | 生产方式 |
| --- | --- | --- |
| Hi-Res Terrain Corrected | 12.5 米 | ASF 用 SRTM 等源 DEM 校正 ALOS PALSAR 雷达影像，包内地形文件经过重采样。 |
| SRTMGL1 v003 | 1 角秒，约 30 米 | 奋进号航天飞机在 2000 年通过雷达干涉测高。第三版引入 ASTER、GMTED2010 或 NED 填补空洞。 |
| SRTMGL3 v003 | 3 角秒，约 90 米 | 同源 SRTM 雷达高程的较粗网格版本，同样包含第三版补洞。 |
| NASADEM HGT v001 | 1 角秒，约 30 米 | 重处理 SRTM 雷达观测，用 ICESat 激光控制点改进定位，并融合 ASTER、ALOS PRISM 等数据补洞。 |

SRTM 和 NASADEM 主要覆盖北纬 60° 至南纬 56° 的陆地。 [NASA DEM 产品对比指南](https://lpdaac.usgs.gov/documents/642/DEM_Comparison_Guide.pdf#page=2)

ASF 高分 RTC 按完整采集时间从新到旧处理。已取得的新景有效像元原样保留，旧景只写入尚无有效值的位置。采集时间来自雷达影像，包内高程源数据有自己的测绘时间。 [ASF 产品指南](https://earthdata.nasa.gov/s3fs-public/2024-10/ASF-SAR-ALOS-PALSAR-RTC-User-Guide.pdf#page=3)

查询后的覆盖率来自景幅，拼接完成后会按所选范围内的有效像元重新统计。所有拼接成果使用 WGS 84 经纬度坐标系（EPSG:4326）。高分 RTC 使用 0.4 角秒网格（赤道附近约 12 米，东西向地面间距随纬度变化）；SRTM、NASADEM 保持源产品的 1 或 3 角秒间距。重投影使用最近邻，保留源产品的高程值和垂直基准。计算中排除源 NoData、非有限值、常见填充值及超出地球高程范围的值。

仍有 NoData 时，文件名会加上 `_partial`，界面会提示实际覆盖率。旧 UTM 镶嵌成果继续留在原路径。重新执行下载并裁剪时，程序会复用已有原始分景，单独生成 EPSG:4326 成果。

下载遇到读取超时等临时网络错误时，程序会自动重试两次。某景三次尝试仍失败时，会记录景号并继续拼接其他景。即便较旧景填满了空洞，该次成果仍标记为 `_partial`，以便重新运行时再尝试获取失败的景。

## 源码运行和打包

在项目目录的 PowerShell 中运行：

```powershell
conda activate geo
python -m pip install -r requirements.txt
python index.py
```

使用独立的 Windows Python 3.12 环境打包单文件 EXE。将第一行的 `python.exe` 指向本机安装：

```powershell
& 'D:\App\python312\python.exe' -m venv build\packaging-venv
& '.\build\packaging-venv\Scripts\python.exe' -m pip install -r requirements.txt pyinstaller==6.22.3
& '.\build\packaging-venv\Scripts\python.exe' -m PyInstaller --noconfirm ASF-DEM-Downloader.spec
```

`index.py` 是程序入口，`src/` 包含界面、ASF 查询和下载逻辑，`src/img/` 提供窗口与按钮图标，`data/provinces.gpkg` 提供工作所需的省界。
