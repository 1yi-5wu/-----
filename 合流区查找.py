import requests
import os
import time
import math
import json
from io import BytesIO
from PIL import Image, ImageDraw, ImageFont
from dotenv import load_dotenv

load_dotenv()

# --- 配置区 ---
AK = os.environ.get('BAIDU_API_KEY', '')
SAVE_DIR = os.environ.get('SAVE_DIR', './merge_areas')
BAIDU_BASE = 'https://api.map.baidu.com'

if not os.path.exists(SAVE_DIR):
    os.makedirs(SAVE_DIR)


class RateLimiter:
    def __init__(self, min_interval=0.2):
        self.min_interval = min_interval
        self.last_call = 0.0

    def wait(self):
        elapsed = time.time() - self.last_call
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self.last_call = time.time()


limiter = RateLimiter()


# --- 坐标转换 (BD-09 → WGS84) ---

_X_PI = math.pi * 3000.0 / 180.0
_A = 6378245.0
_EE = 0.00669342162296594323


def _transformlat(lng, lat):
    ret = -100.0 + 2.0 * lng + 3.0 * lat + 0.2 * lat * lat + \
          0.1 * lng * lat + 0.2 * math.sqrt(abs(lng))
    ret += (20.0 * math.sin(6.0 * lng * math.pi) + 20.0 *
            math.sin(2.0 * lng * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(lat * math.pi) + 40.0 *
            math.sin(lat / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (160.0 * math.sin(lat / 12.0 * math.pi) + 320 *
            math.sin(lat * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def _transformlng(lng, lat):
    ret = 300.0 + lng + 2.0 * lat + 0.1 * lng * lng + \
          0.1 * lng * lat + 0.1 * math.sqrt(abs(lng))
    ret += (20.0 * math.sin(6.0 * lng * math.pi) + 20.0 *
            math.sin(2.0 * lng * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(lng * math.pi) + 40.0 *
            math.sin(lng / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (150.0 * math.sin(lng / 12.0 * math.pi) + 300.0 *
            math.sin(lng / 30.0 * math.pi)) * 2.0 / 3.0
    return ret


def _bd09_to_gcj02(bd_lng, bd_lat):
    x = bd_lng - 0.0065
    y = bd_lat - 0.006
    z = math.sqrt(x * x + y * y) - 0.00002 * math.sin(y * _X_PI)
    theta = math.atan2(y, x) - 0.000003 * math.cos(x * _X_PI)
    return z * math.cos(theta), z * math.sin(theta)


def _gcj02_to_wgs84(gcj_lng, gcj_lat):
    dlat = _transformlat(gcj_lng - 105.0, gcj_lat - 35.0)
    dlng = _transformlng(gcj_lng - 105.0, gcj_lat - 35.0)
    radlat = gcj_lat / 180.0 * math.pi
    magic = math.sin(radlat)
    magic = 1 - _EE * magic * magic
    sqrtmagic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((_A * (1 - _EE)) / (magic * sqrtmagic) * math.pi)
    dlng = (dlng * 180.0) / (_A / sqrtmagic * math.cos(radlat) * math.pi)
    return gcj_lng - dlng, gcj_lat - dlat


def bd09_to_wgs84(bd_lng, bd_lat):
    gcj_lng, gcj_lat = _bd09_to_gcj02(bd_lng, bd_lat)
    return _gcj02_to_wgs84(gcj_lng, gcj_lat)


def _lnglat_to_tile(lng, lat, zoom):
    n = 2.0 ** zoom
    x = int((lng + 180.0) / 360.0 * n)
    y = int((1.0 - math.log(math.tan(math.radians(lat)) +
             1.0 / math.cos(math.radians(lat))) / math.pi) / 2.0 * n)
    return x, y


def _api_get(url, params, retries=3):
    for attempt in range(retries):
        limiter.wait()
        try:
            resp = requests.get(url, params=params, timeout=10)
            try:
                data = resp.json()
            except ValueError:
                print(f"返回非JSON (状态码={resp.status_code}): {resp.text[:200]}")
                if attempt < retries - 1:
                    time.sleep(2 ** attempt)
                continue
            if data.get('status') == 0:
                return data
            print(f"API 错误: {data.get('message')} (status={data.get('status')})")
            return None
        except requests.RequestException as e:
            print(f"请求失败 (第{attempt+1}次): {e}")
            if attempt < retries - 1:
                time.sleep(2 ** attempt)
    return None


# --- 地理编码 ---

def geocode_address(address):
    """将地址文字转为 (经度, 纬度)，失败返回 None"""
    data = _api_get(f'{BAIDU_BASE}/geocoding/v3/', {
        'ak': AK,
        'address': address,
        'output': 'json',
    })
    if data and data.get('result'):
        loc = data['result']['location']
        return loc['lng'], loc['lat']
    return None


# --- POI 搜索合流区 ---

MERGE_KEYWORDS = '匝道|高速入口|合流|汇入'


def search_merge_area_pois(lng, lat, radius=5000):
    """在坐标周围 radius 米内搜索合流区相关 POI"""
    results = []
    page = 0
    while page < 20:
        data = _api_get(f'{BAIDU_BASE}/place/v2/search', {
            'ak': AK,
            'query': MERGE_KEYWORDS,
            'location': f'{lat},{lng}',
            'radius': radius,
            'scope': 2,
            'page_size': 20,
            'page_num': page,
            'output': 'json',
        })
        if not data:
            break
        pois = data.get('results', [])
        if not pois:
            break
        for p in pois:
            loc = p.get('location', {})
            results.append({
                'name': p.get('name', ''),
                'location': f"{loc.get('lng', '')},{loc.get('lat', '')}",
                'address': p.get('address', ''),
                'distance': p.get('detail_info', {}).get('distance', ''),
            })
        total = data.get('total', 0)
        if (page + 1) * 20 >= total:
            break
        page += 1
    return results


# --- 去重过滤 ---

def _approx_distance(loc1, loc2):
    lng1, lat1 = map(float, loc1.split(','))
    lng2, lat2 = map(float, loc2.split(','))
    dx = (lng2 - lng1) * 111000 * math.cos(math.radians((lat1 + lat2) / 2))
    dy = (lat2 - lat1) * 111000
    return math.sqrt(dx * dx + dy * dy)


def filter_and_deduplicate(pois, min_dist=50):
    if not pois:
        return []
    deduped = [pois[0]]
    for p in pois[1:]:
        is_dup = False
        for i, existing in enumerate(deduped):
            if _approx_distance(p['location'], existing['location']) < min_dist:
                if len(p['name']) > len(existing['name']):
                    deduped[i] = p
                is_dup = True
                break
        if not is_dup:
            deduped.append(p)
    return deduped


def load_existing_locations():
    """从 SAVE_DIR 中读取已保存的合流区坐标"""
    existing = []
    if not os.path.exists(SAVE_DIR):
        return existing
    for f in os.listdir(SAVE_DIR):
        if not f.endswith('.json'):
            continue
        try:
            with open(os.path.join(SAVE_DIR, f), 'r', encoding='utf-8') as fp:
                meta = json.load(fp)
            loc = meta.get('location', '')
            if loc:
                existing.append({
                    'location': loc,
                    'coordtype': meta.get('coordtype', 'bd09'),
                    'name': meta.get('name', f),
                })
        except Exception:
            continue
    return existing


def filter_existing(pois, existing, min_dist=200):
    """排除与已保存记录距离过近的点"""
    if not existing:
        return pois
    kept = []
    for p in pois:
        is_existing = False
        for ex in existing:
            # 统一转 WGS84 比较距离
            p_loc = p['location']
            ex_loc = ex['location']
            if _approx_distance(p_loc, ex_loc) < min_dist:
                is_existing = True
                break
        if not is_existing:
            kept.append(p)
        else:
            print(f"  排除已存在: {p['name']}")
    return kept


# --- 卫星图下载 ---

ESRI_TILE_URL = 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile'
GOOGLE_TILE_URL = 'https://mt1.google.com/vt/lyrs=s&x={x}&y={y}&z={z}'
OVERPASS_URL = 'https://overpass-api.de/api/interpreter'


def _add_scale_bar(image, lat, zoom):
    """在图片左下角绘制比例尺"""
    resolution = 156543.03392804097 * math.cos(math.radians(lat)) / (2 ** zoom)
    for d in [10, 20, 50, 100, 200, 500, 1000]:
        px = d / resolution
        if px < image.width * 0.25:
            bar_m, bar_px = d, int(px)
            break
    else:
        bar_m, bar_px = 100, int(100 / resolution)

    margin, bar_h = 20, 8
    x, y = margin, image.height - margin - bar_h

    draw = ImageDraw.Draw(image)
    draw.rectangle([x - 4, y - 24, x + bar_px + 4, y + bar_h + 6], fill=(255, 255, 255, 200))
    draw.rectangle([x, y, x + bar_px, y + bar_h], fill='black', outline='black')

    try:
        font = ImageFont.truetype("arial.ttf", 16)
    except OSError:
        font = ImageFont.load_default()

    label = f"{bar_m}m" if bar_m >= 1 else f"{bar_m * 100:.0f}cm"
    draw.text((x, y - 22), label, fill='black', font=font)


def get_satellite_image(location, name, zoom=20, grid=8, coordtype='bd09'):
    """下载卫星瓦片并拼接成一张大图
    coordtype: 'bd09' 表示百度坐标(会自动转WGS84), 'wgs84' 表示已转换
    """
    lng, lat = map(float, location.split(','))
    if coordtype == 'bd09':
        wgs_lng, wgs_lat = bd09_to_wgs84(lng, lat)
    else:
        wgs_lng, wgs_lat = lng, lat
    cx, cy = _lnglat_to_tile(wgs_lng, wgs_lat, zoom)

    half = (grid - 1) // 2
    result = Image.new('RGB', (grid * 256, grid * 256))
    ok = 0

    for i in range(grid):
        for j in range(grid):
            tx = cx - half + i
            ty = cy - half + j
            limiter.wait()
            try:
                # 优先用 Google（需梯子），失败回退 ESRI
                url = GOOGLE_TILE_URL.format(x=tx, y=ty, z=zoom)
                resp = requests.get(url, timeout=15,
                                    headers={'User-Agent': 'Mozilla/5.0'})
                if resp.status_code != 200 or len(resp.content) <= 1000:
                    url = f'{ESRI_TILE_URL}/{zoom}/{ty}/{tx}'
                    resp = requests.get(url, timeout=15,
                                        headers={'User-Agent': 'Mozilla/5.0'})
                if resp.status_code == 200 and len(resp.content) > 1000:
                    tile = Image.open(BytesIO(resp.content))
                    result.paste(tile, (i * 256, j * 256))
                    ok += 1
            except Exception as e:
                print(f"    瓦片({tx},{ty})失败: {e}")

    filepath = os.path.join(SAVE_DIR, f"{name}.png")
    _add_scale_bar(result, wgs_lat, zoom)
    result.save(filepath)
    print(f"  已保存: {name}.png ({ok}/{grid*grid}瓦片, {result.width}x{result.height})")

    # 保存元数据
    resolution = 156543.03392804097 * math.cos(math.radians(wgs_lat)) / (2 ** zoom)
    meta = {
        'name': name,
        'location': location,
        'coordtype': coordtype,
        'zoom': zoom,
        'grid': grid,
        'resolution_m_per_px': round(resolution, 6),
    }
    with open(filepath.replace('.png', '.json'), 'w', encoding='utf-8') as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)


# --- OSM 道路数据查找合流点 ---

def _haversine_m(lat1, lon1, lat2, lon2):
    """两点间距离（米）"""
    R = 6371000
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) * \
        math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    return R * 2 * math.asin(math.sqrt(a))


def find_merge_points(wgs_lng, wgs_lat, radius=800):
    """从 OSM 数据中查找匝道合入主路的精确坐标"""
    query = f"""
[out:json][timeout:30];
(
  way["highway"~"motorway|trunk|primary"](around:{radius},{wgs_lat},{wgs_lng});
  way["highway"~"motorway_link|trunk_link|primary_link"](around:{radius},{wgs_lat},{wgs_lng});
);
out geom;
"""
    try:
        limiter.wait()
        resp = requests.post(OVERPASS_URL, data={'data': query}, timeout=45)
        if resp.status_code != 200:
            print(f"Overpass 状态码 {resp.status_code}")
            return []
        data = resp.json()
    except requests.Timeout:
        print("Overpass 超时")
        return []
    except Exception as e:
        print(f"Overpass 异常: {e}")
        return []

    # 统计返回数据
    main_count = 0
    link_count = 0
    main_nodes = []
    for el in data.get('elements', []):
        if el.get('type') != 'way':
            continue
        hw = el.get('tags', {}).get('highway', '')
        if hw in ('motorway', 'trunk', 'primary'):
            main_count += 1
            for node in el.get('geometry', []):
                main_nodes.append((node['lat'], node['lon']))
        elif hw in ('motorway_link', 'trunk_link', 'primary_link'):
            link_count += 1

    if not main_nodes:
        print(f"OSM无数据(主路={main_count}, 匝道={link_count})")
        return []
    elif link_count == 0:
        print(f"OSM无匝道(主路={main_count})")
        return []

    MATCH_DIST = 20  # 匹配阈值：匝道端点距主路节点 20m 以内

    # 找合流点: 匝道端点靠近主路节点
    merge_points = []
    for el in data.get('elements', []):
        if el.get('type') != 'way':
            continue
        hw = el.get('tags', {}).get('highway', '')
        if hw not in ('motorway_link', 'trunk_link', 'primary_link'):
            continue
        geom = el.get('geometry', [])
        if len(geom) < 2:
            continue
        name = el.get('tags', {}).get('name', el.get('tags', {}).get('ref', ''))

        # 只检查匝道终点（on-ramp 终点在主路上，off-ramp 终点在低等级路上）
        oneway = el.get('tags', {}).get('oneway', 'yes')
        candidates = [
            (geom[-1]['lat'], geom[-1]['lon']),  # 终点
        ]
        # 非单向路补充检查起点
        if oneway == 'no':
            candidates.append((geom[0]['lat'], geom[0]['lon']))

        best_mp = None
        best_dist = MATCH_DIST + 1
        for c_lat, c_lon in candidates:
            for m_lat, m_lon in main_nodes:
                d = _haversine_m(c_lat, c_lon, m_lat, m_lon)
                if d < best_dist:
                    best_dist = d
                    best_mp = {'lat': c_lat, 'lon': c_lon}

        if best_mp and best_dist <= MATCH_DIST:
            merge_points.append({
                'lng': best_mp['lon'],
                'lat': best_mp['lat'],
                'name': f"{name}_合流点" if name else "合流点",
            })

    return merge_points


# --- 主流程 ---

def find_and_download(address_or_coords, radius=5000):
    # 解析输入
    if ',' in address_or_coords and address_or_coords.replace(',', '').replace('.', '').replace('-', '').isdigit():
        parts = address_or_coords.split(',')
        lng, lat = parts[0], parts[1]
        print(f"使用坐标: 经度={lng}, 纬度={lat}")
    else:
        print(f"地理编码: {address_or_coords} ...")
        result = geocode_address(address_or_coords)
        if not result:
            print("地址解析失败")
            return
        lng, lat = result
        print(f"坐标: 经度={lng}, 纬度={lat}")

    # 搜索合流区 POI
    print(f"\n搜索半径 {radius}m 内的合流区 ...")
    pois = search_merge_area_pois(lng, lat, radius)
    print(f"找到 {len(pois)} 个 POI")

    # 过滤排除项
    EXCLUDE_KEYWORDS = ['交叉', '服务区', '检查站']
    pois = [p for p in pois if not any(kw in p['name'] + p.get('address', '') for kw in EXCLUDE_KEYWORDS)]
    print(f"过滤后 {len(pois)} 个\n")

    if not pois:
        print("未找到合流区")
        return

    # 通过 OSM 查找精确合流点
    print("\n查询 OSM 道路数据定位合流点 ...")
    final_points = []
    for p in pois:
        lng_p, lat_p = map(float, p['location'].split(','))
        wgs_lng, wgs_lat = bd09_to_wgs84(lng_p, lat_p)
        print(f"  {p['name']} ...", end=' ')
        mps = find_merge_points(wgs_lng, wgs_lat)
        if mps:
            for mp in mps:
                final_points.append({
                    'name': f"{p['name']}_{mp['name']}",
                    'location': f"{mp['lng']},{mp['lat']}",
                    'coordtype': 'wgs84',
                })
            print(f"找到 {len(mps)} 个合流点")
        else:
            final_points.append({
                'name': p['name'],
                'location': p['location'],
                'coordtype': 'bd09',
            })
            print("未找到合流点, 使用 POI 坐标")

    print(f"\n最终 {len(final_points)} 个目标\n")

    # 下载卫星图
    for i, p in enumerate(final_points):
        desc = p['name'].replace(' ', '_').replace('/', '_')
        print(f"[{i+1}] {p['name']}  坐标={p['location']}")
        get_satellite_image(p['location'], f"merge_{i}_{desc}",
                           coordtype=p.get('coordtype', 'bd09'))

    print(f"\n完成，共保存 {len(final_points)} 张卫星图到 {SAVE_DIR}/")


# --- 交互入口 ---

if __name__ == '__main__':
    location = input("请输入要查找的区域名称或坐标(经度,纬度): ").strip()
    if not location:
        print("输入不能为空")
    else:
        radius_input = input("搜索半径(米)，直接回车默认5000: ").strip()
        radius = int(radius_input) if radius_input else 5000
        find_and_download(location, radius)
