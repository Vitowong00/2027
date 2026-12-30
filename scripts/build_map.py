"""把 data/*.json 的诗词地名渲染成一个自包含的本地 HTML 地图（site/map.html）。

用法：python scripts/build_map.py
依赖：site/assets/china.json、site/assets/cities.json、site/assets/echarts.min.js
"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
ASSETS = ROOT / "site" / "assets"
OUTPUT = ROOT / "site" / "map.html"

CITY_SUFFIX = re.compile(r"(市|地区|自治州|盟)$")


def load_days():
    days = []
    for path in sorted(DATA_DIR.glob("*.json")):
        if not path.stem.isdigit():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        for day in payload.get("days", []):
            if isinstance(day, dict) and day.get("date"):
                days.append(day)
    days.sort(key=lambda d: d["date"])
    return days


def resolve_coord(place, cities, provinces):
    name = (place or {}).get("name", "")
    province = (place or {}).get("province", "")
    for key in (name, CITY_SUFFIX.sub("", name)):
        if key and key in cities:
            return cities[key]
    for key in (province, f"{province}市", f"{province}省"):
        if key and key in provinces:
            return provinces[key]
    return None


def build_poems():
    days = load_days()
    lookup = json.loads((ASSETS / "cities.json").read_text(encoding="utf-8"))
    cities, provinces = lookup["cities"], lookup["provinces"]

    poems, missing = [], []
    for day in days:
        place = day.get("place") or {}
        coord = resolve_coord(place, cities, provinces)
        if not coord:
            missing.append(day)
            continue
        sentence = day.get("sentence", "")
        author = day.get("author", "")
        title = day.get("title", "")
        # 新版句子自带「——作者《题》」尾巴，避免和作者行重复
        sentence = re.sub(r"\s*——[^\n]*《[^\n]*》\s*$", "", sentence).strip()
        poems.append({
            "date": day["date"],
            "city": place.get("name", ""),
            "province": place.get("province", ""),
            "lng": coord[0],
            "lat": coord[1],
            "sentence": sentence,
            "author": author,
            "title": title,
            "appreciation": day.get("appreciation", ""),
            "image": day.get("image", ""),
        })
    return poems, missing, len(days)


TEMPLATE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>2027 · 诗词地图</title>
<style>
  :root { --bg:#0f1115; --panel:#171a21; --line:#2a2f3a; --text:#e8e6e3; --muted:#9aa0a6; --accent:#8b5cf6; }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--text);
         font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif; }
  header { padding:18px 24px 8px; display:flex; align-items:baseline; gap:16px; flex-wrap:wrap; }
  h1 { font-size:20px; margin:0; font-weight:600; letter-spacing:.04em; }
  #stats { color:var(--muted); font-size:13px; }
  #stats b { color:var(--text); font-weight:600; }
  main { display:flex; gap:16px; padding:0 24px 24px; height:calc(100vh - 96px); min-height:520px; }
  #map { flex:1; min-width:0; background:var(--panel); border:1px solid var(--line); border-radius:12px; }
  aside { width:340px; display:flex; flex-direction:column; background:var(--panel);
          border:1px solid var(--line); border-radius:12px; overflow:hidden; }
  #timeline { padding:14px 16px; border-bottom:1px solid var(--line); }
  #timeline input { width:100%; accent-color:var(--accent); }
  #timelineLabel { font-size:12px; color:var(--muted); margin-bottom:6px; display:flex; justify-content:space-between; }
  #list { overflow-y:auto; padding:8px 12px 16px; }
  .item { padding:10px 10px; border-bottom:1px solid var(--line); cursor:default; }
  .item:last-child { border-bottom:none; }
  .item .date { font-size:12px; color:var(--muted); display:flex; justify-content:space-between; }
  .item .sentence { margin:6px 0 4px; font-size:14px; line-height:1.6; white-space:pre-wrap; }
  .item .author { font-size:12px; color:var(--muted); }
  .item .appr { margin-top:6px; font-size:12px; color:#b9b6c9; line-height:1.6; display:none; }
  .item.open .appr { display:block; }
  .hint { color:var(--muted); font-size:13px; padding:16px; }
  @media (max-width: 860px) {
    main { flex-direction:column; height:auto; }
    #map { height:52vh; }
    aside { width:auto; height:44vh; }
  }
</style>
</head>
<body>
<header>
  <h1>2027 · 诗词地图</h1>
  <span id="stats"></span>
</header>
<main>
  <div id="map"></div>
  <aside>
    <div id="timeline">
      <div id="timelineLabel"><span>截至</span><span id="timelineDate"></span></div>
      <input id="slider" type="range" min="0" max="0" value="0">
    </div>
    <div id="list"><div class="hint">点击地图上的城市，查看那天的诗。</div></div>
  </aside>
</main>
<script>__ECHARTS__</script>
<script>window.CHINA = __CHINA__;</script>
<script>window.POEMS = __POEMS__;</script>
<script>
(function () {
  var POEMS = window.POEMS || [];
  var chart = echarts.init(document.getElementById('map'));
  echarts.registerMap('china', window.CHINA);

  var dates = Array.from(new Set(POEMS.map(function (p) { return p.date; }))).sort();
  var slider = document.getElementById('slider');
  var timelineDate = document.getElementById('timelineDate');
  var statsEl = document.getElementById('stats');
  var listEl = document.getElementById('list');
  slider.max = Math.max(0, dates.length - 1);
  slider.value = slider.max;

  function visible() {
    if (!dates.length) return [];
    var cutoff = dates[Number(slider.value)] || dates[dates.length - 1];
    return POEMS.filter(function (p) { return p.date <= cutoff; });
  }

  function aggregate(items) {
    var map = {};
    items.forEach(function (p) {
      var key = p.city || p.province;
      if (!map[key]) map[key] = { name: key, province: p.province, lng: p.lng, lat: p.lat, count: 0, poems: [] };
      map[key].count += 1;
      map[key].poems.push(p);
    });
    return Object.values(map);
  }

  function renderStats(items, groups) {
    var provinces = new Set(items.map(function (p) { return p.province; }));
    statsEl.innerHTML = '去过 <b>' + groups.length + '</b> 座城 · <b>' + provinces.size +
      '</b> 个省 · 已读 <b>' + items.length + '</b> 首';
  }

  function renderList(poems, title) {
    if (!poems.length) { listEl.innerHTML = '<div class="hint">这里还没有诗。</div>'; return; }
    var html = '';
    if (title) html += '<div class="hint" style="padding:8px 4px">' + title + '</div>';
    poems.slice().reverse().forEach(function (p) {
      var appr = p.appreciation ? '<div class="appr">' + escapeHtml(p.appreciation) + '</div>' : '';
      html += '<div class="item" onclick="this.classList.toggle(\\'open\\')">' +
        '<div class="date"><span>' + p.date + '</span><span>' + escapeHtml(p.city) + '</span></div>' +
        '<div class="sentence">' + escapeHtml(p.sentence) + '</div>' +
        '<div class="author">' + escapeHtml(p.author ? '—— ' + p.author + (p.title ? '《' + p.title + '》' : '') : '') + '</div>' +
        appr + '</div>';
    });
    listEl.innerHTML = html;
  }

  function escapeHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c];
    });
  }

  function draw() {
    var items = visible();
    var groups = aggregate(items);
    renderStats(items, groups);
    timelineDate.textContent = dates.length ? dates[Number(slider.value)] : '';
    renderList(items, '共 ' + items.length + ' 首（按日期倒序）');

    chart.setOption({
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'item',
        formatter: function (params) {
          if (params.seriesType !== 'scatter') return '';
          var g = params.data;
          return '<b>' + escapeHtml(g.name) + '</b> · ' + g.count + ' 首<br>' +
            escapeHtml(g.last || '');
        }
      },
      geo: {
        map: 'china',
        roam: true,
        zoom: 1.15,
        itemStyle: { areaColor: '#1d2130', borderColor: '#39405a', borderWidth: 0.6 },
        emphasis: { itemStyle: { areaColor: '#262b3d' }, label: { show: false } },
        select: { disabled: true }
      },
      series: [{
        type: 'scatter',
        coordinateSystem: 'geo',
        data: groups.map(function (g) {
          var last = g.poems[g.poems.length - 1];
          return {
            name: g.name, value: [g.lng, g.lat, g.count], count: g.count,
            last: last.date + ' ' + last.sentence.split('\\n')[0],
            poems: g.poems
          };
        }),
        symbolSize: function (val) { return Math.min(30, 7 + val[2] * 4.5); },
        itemStyle: {
          color: '#a78bfa', shadowBlur: 12, shadowColor: 'rgba(139,92,246,.45)',
          borderColor: '#e9e4ff', borderWidth: 0.8
        },
        emphasis: { scale: 1.4, itemStyle: { color: '#c4b5fd' } }
      }]
    });

    chart.off('click');
    chart.on('click', function (params) {
      if (params.seriesType !== 'scatter') return;
      renderList(params.data.poems, params.data.name + ' · ' + params.data.count + ' 首');
    });
  }

  slider.addEventListener('input', draw);
  window.addEventListener('resize', function () { chart.resize(); });
  draw();
})();
</script>
</body>
</html>
"""


def main():
    poems, missing, total = build_poems()
    china = json.loads((ASSETS / "china.json").read_text(encoding="utf-8"))
    echarts_js = (ASSETS / "echarts.min.js").read_text(encoding="utf-8")

    html = (TEMPLATE
            .replace("__ECHARTS__", echarts_js)
            .replace("__CHINA__", json.dumps(china, ensure_ascii=False, separators=(",", ":")))
            .replace("__POEMS__", json.dumps(poems, ensure_ascii=False, separators=(",", ":"))))
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(html, encoding="utf-8")
    print(f"days={total} mapped={len(poems)} missing_place={len(missing)} -> {OUTPUT} ({OUTPUT.stat().st_size/1024:.0f} KB)")


if __name__ == "__main__":
    main()
