import os
import sys
import json
import math
import csv

sys.stdout.reconfigure(encoding='utf-8')

import matplotlib
matplotlib.rcParams['font.sans-serif'] = ['SimHei', 'Microsoft YaHei', 'DejaVu Sans']
matplotlib.rcParams['axes.unicode_minus'] = False

SAVE_DIR = os.environ.get('SAVE_DIR', './merge_areas')
RESULT_FILE = os.path.join(SAVE_DIR, 'result.csv')


def list_images():
    images = []
    for f in sorted(os.listdir(SAVE_DIR)):
        if not f.endswith('.png'):
            continue
        json_path = os.path.join(SAVE_DIR, f.replace('.png', '.json'))
        if not os.path.exists(json_path):
            continue
        images.append((f, json_path))
    return images


def load_meta(json_path):
    with open(json_path, 'r', encoding='utf-8') as f:
        return json.load(f)


def measure(image_path, meta):
    import matplotlib
    matplotlib.use('TkAgg')
    import matplotlib.pyplot as plt
    import matplotlib.image as mpimg
    from matplotlib.widgets import Button

    img = mpimg.imread(image_path)
    fig, ax = plt.subplots(1, 1, figsize=(12, 13))
    plt.subplots_adjust(bottom=0.1)
    ax.imshow(img)
    ax.set_title(f"{meta['name']}\n请点击下方按钮选择测量模式", fontsize=12)

    print("  左键选点 | 滚轮缩放 | 中键拖动 | Backspace删点 | Ctrl+Z撤销 | 保存按钮标记保留结果")

    result = {'length_m': None, 'taper_m': None, 'angle_deg': None, 'saved': False}
    resolution = meta['resolution_m_per_px']

    drawn_pts = []      # 当前正在放置的测量点标记
    drawn_meas = []     # 已完成的测量线
    drawn_lane = []     # 车道宽标注（跨模式保留）
    pts = []            # 当前收集的坐标点
    mode = {'current': 'idle'}
    pan = {'active': False, 'x': 0, 'y': 0, 'xlim': None, 'ylim': None}
    lane_ref = {'px_len': 0, 'angle': 0}

    ghost_line, = ax.plot([], [], 'g--', linewidth=2, alpha=0.6)
    ghost_line.set_visible(False)

    ax_len = plt.axes([0.02, 0.02, 0.11, 0.05])
    ax_tap = plt.axes([0.15, 0.02, 0.11, 0.05])
    ax_ang = plt.axes([0.28, 0.02, 0.11, 0.05])
    ax_lane = plt.axes([0.41, 0.02, 0.11, 0.05])
    ax_clr = plt.axes([0.54, 0.02, 0.11, 0.05])
    ax_save = plt.axes([0.83, 0.02, 0.11, 0.05])
    btn_len = Button(ax_len, '测加速车道')
    btn_tap = Button(ax_tap, '渐变段')
    btn_ang = Button(ax_ang, '测角度')
    btn_lane = Button(ax_lane, '车道宽')
    btn_clr = Button(ax_clr, '清除')
    btn_save = Button(ax_save, '保存结果')

    def _clear_pts():
        for a in drawn_pts:
            a.remove()
        drawn_pts.clear()
        pts.clear()
        ghost_line.set_visible(False)
        fig.canvas.draw_idle()

    def _clear_all():
        for a in drawn_pts:
            a.remove()
        drawn_pts.clear()
        for a in drawn_meas:
            a.remove()
        drawn_meas.clear()
        pts.clear()
        ghost_line.set_visible(False)
        fig.canvas.draw_idle()

    def _update_title():
        info = []
        if result['length_m'] is not None:
            info.append(f"长度={result['length_m']}m")
        if result['taper_m'] is not None:
            info.append(f"渐变段={result['taper_m']}m")
        if result['angle_deg'] is not None:
            info.append(f"角度={result['angle_deg']}°")
        status = ' | '.join(info) if info else '请点击下方按钮选择测量模式'
        tag = '  [已保存]' if result['saved'] else ''
        ax.set_title(f"{meta['name']}\n{status}{tag}", fontsize=12)
        fig.canvas.draw_idle()

    # --- 按钮 ---
    def on_btn_length(event):
        _clear_pts()
        mode['current'] = 'length'
        ax.set_title(f"{meta['name']}\n测加速车道: 左键点击 A=车道起点 B=合流点", fontsize=12)
        fig.canvas.draw_idle()

    def on_btn_taper(event):
        _clear_pts()
        mode['current'] = 'taper'
        ax.set_title(f"{meta['name']}\n渐变段: 左键点击 A=渐变段起点 B=渐变段终点", fontsize=12)
        fig.canvas.draw_idle()

    def on_btn_angle(event):
        _clear_pts()
        mode['current'] = 'angle'
        ax.set_title(f"{meta['name']}\n测角度: 左键点击 A=起点 B=合流点 C=主路方向点", fontsize=12)
        fig.canvas.draw_idle()

    def on_btn_lane(event):
        _clear_pts()
        lane_ref['px_len'] = 0
        mode['current'] = 'lane_pick'
        ax.set_title(f"{meta['name']}\n车道宽: 左键点击两点标记参考车道宽度", fontsize=12)
        fig.canvas.draw_idle()

    def on_btn_clear(event):
        _clear_all()
        mode['current'] = 'idle'
        result['length_m'] = None
        result['taper_m'] = None
        result['angle_deg'] = None
        ax.set_title(f"{meta['name']}\n已清除，请点击按钮选择测量模式", fontsize=12)
        fig.canvas.draw_idle()

    def on_btn_save(event):
        result['saved'] = True
        print("  已标记保存")
        _update_title()

    # --- 滚轮缩放 ---
    def on_scroll(event):
        if event.inaxes != ax:
            return
        factor = 1.3 if event.button == 'up' else 1 / 1.3
        xl, xr = ax.get_xlim()
        yb, yt = ax.get_ylim()
        xc, yc = event.xdata, event.ydata
        rx = (xc - xl) / (xr - xl)
        ry = (yc - yb) / (yt - yb)
        w = (xr - xl) / factor
        h = (yt - yb) / factor
        ax.set_xlim(xc - w * rx, xc + w * (1 - rx))
        ax.set_ylim(yc - h * ry, yc + h * (1 - ry))
        fig.canvas.draw_idle()

    # --- 鼠标按下 ---
    def on_press(event):
        if event.inaxes != ax:
            return
        if event.button == 2:
            pan['active'] = True
            pan['x'] = event.x
            pan['y'] = event.y
            pan['xlim'] = list(ax.get_xlim())
            pan['ylim'] = list(ax.get_ylim())
        elif event.button == 1 and mode['current'] != 'idle':
            if mode['current'] == 'lane_stamp':
                _stamp_lane(event.xdata, event.ydata)
                return

            pts.append((event.xdata, event.ydata))
            color = 'g' if mode['current'] == 'lane_pick' else \
                    'r' if mode['current'] == 'length' else \
                    'm' if mode['current'] == 'taper' else 'b'
            marker = ax.plot(event.xdata, event.ydata, color + 'o', markersize=8)[0]
            drawn_pts.append(marker)
            fig.canvas.draw_idle()

            if mode['current'] == 'lane_pick' and len(pts) >= 2:
                _finish_lane_pick(pts[:2])
                pts.clear()
            elif mode['current'] in ('length', 'taper', 'angle'):
                needed = 2 if mode['current'] in ('length', 'taper') else 3
                if len(pts) >= needed:
                    _finish_measurement(pts[:needed])
                    pts.clear()

    def _finish_lane_pick(p):
        for a in drawn_pts:
            drawn_lane.append(a)
        drawn_pts.clear()
        a, b = p
        px_len = math.sqrt((b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2)
        lane_ref['px_len'] = px_len
        lane_ref['angle'] = math.atan2(b[1] - a[1], b[0] - a[0])
        width_m = px_len * resolution
        print(f"  参考车道宽: {width_m:.1f} m")
        drawn_lane.append(ax.plot([a[0], b[0]], [a[1], b[1]], 'g-', linewidth=2)[0])
        mode['current'] = 'lane_stamp'
        ax.set_title(f"{meta['name']}\n车道宽={width_m:.1f}m | 移动鼠标定位，左键标注",
                     fontsize=12)
        fig.canvas.draw_idle()

    def _stamp_lane(mx, my):
        hdx = lane_ref['px_len'] / 2 * math.cos(lane_ref['angle'])
        hdy = lane_ref['px_len'] / 2 * math.sin(lane_ref['angle'])
        stamped = ax.plot([mx - hdx, mx + hdx], [my - hdy, my + hdy],
                          'g-', linewidth=2)[0]
        drawn_lane.append(stamped)
        fig.canvas.draw_idle()

    def _finish_measurement(p):
        cur_mode = mode['current']
        mode['current'] = 'idle'
        for a in drawn_pts:
            drawn_meas.append(a)
        drawn_pts.clear()

        if len(p) == 2:
            a, b = p
            dx = (b[0] - a[0]) * resolution
            dy = (b[1] - a[1]) * resolution
            length = math.sqrt(dx * dx + dy * dy)
            if cur_mode == 'length':
                result['length_m'] = round(length, 1)
                print(f"  车道长度: {length:.1f} m")
                line = ax.plot([a[0], b[0]], [a[1], b[1]], 'r-', linewidth=2)[0]
            else:
                result['taper_m'] = round(length, 1)
                print(f"  渐变段长度: {length:.1f} m")
                line = ax.plot([a[0], b[0]], [a[1], b[1]], 'm-', linewidth=2)[0]
            drawn_meas.append(line)
        else:
            a, b, c = p
            ba = (a[0] - b[0], a[1] - b[1])
            bc = (c[0] - b[0], c[1] - b[1])
            dot = ba[0] * bc[0] + ba[1] * bc[1]
            mag_ba = math.sqrt(ba[0] ** 2 + ba[1] ** 2)
            mag_bc = math.sqrt(bc[0] ** 2 + bc[1] ** 2)
            if mag_ba == 0 or mag_bc == 0:
                angle = 0.0
            else:
                cos_theta = max(-1.0, min(1.0, dot / (mag_ba * mag_bc)))
                angle = math.degrees(math.acos(cos_theta))
            result['angle_deg'] = round(angle, 1)
            print(f"  汇入角度: {angle:.1f}°")
            line = ax.plot([a[0], b[0], c[0]], [a[1], b[1], c[1]], 'b-', linewidth=2)[0]
            drawn_meas.append(line)
        _update_title()

    # --- Backspace 删除最近一个标注点 ---
    def on_key(event):
        if event.key == 'backspace':
            if pts:
                pts.pop()
                if drawn_pts:
                    drawn_pts.pop().remove()
                fig.canvas.draw_idle()

    # --- 中键拖动 + ghost line ---
    def on_motion(event):
        if event.x is None:
            ghost_line.set_visible(False)
            return
        if pan['active']:
            dx = event.x - pan['x']
            dy = event.y - pan['y']
            bbox = ax.get_window_extent()
            dp_x = (pan['xlim'][1] - pan['xlim'][0]) / bbox.width
            dp_y = (pan['ylim'][1] - pan['ylim'][0]) / bbox.height
            ax.set_xlim(pan['xlim'][0] - dx * dp_x, pan['xlim'][1] - dx * dp_x)
            ax.set_ylim(pan['ylim'][0] - dy * dp_y, pan['ylim'][1] - dy * dp_y)
            fig.canvas.draw_idle()
        elif mode['current'] == 'lane_stamp' and event.inaxes == ax and event.xdata is not None:
            mx, my = event.xdata, event.ydata
            hdx = lane_ref['px_len'] / 2 * math.cos(lane_ref['angle'])
            hdy = lane_ref['px_len'] / 2 * math.sin(lane_ref['angle'])
            ghost_line.set_data([mx - hdx, mx + hdx], [my - hdy, my + hdy])
            ghost_line.set_visible(True)
            fig.canvas.draw_idle()
        else:
            ghost_line.set_visible(False)

    def on_release(event):
        if event.button == 2:
            pan['active'] = False

    fig.canvas.mpl_connect('scroll_event', on_scroll)
    fig.canvas.mpl_connect('button_press_event', on_press)
    fig.canvas.mpl_connect('motion_notify_event', on_motion)
    fig.canvas.mpl_connect('button_release_event', on_release)
    fig.canvas.mpl_connect('key_press_event', on_key)

    btn_len.on_clicked(on_btn_length)
    btn_tap.on_clicked(on_btn_taper)
    btn_ang.on_clicked(on_btn_angle)
    btn_lane.on_clicked(on_btn_lane)
    btn_clr.on_clicked(on_btn_clear)
    btn_save.on_clicked(on_btn_save)

    plt.show()

    return result if result['saved'] else None


def save_results(results):
    with open(RESULT_FILE, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['文件名', '名称', '车道长度(m)', '渐变段(m)', '汇入角度(°)'])
        for r in results:
            writer.writerow([
                r['filename'],
                r['name'],
                r.get('length_m', ''),
                r.get('taper_m', ''),
                r.get('angle_deg', ''),
            ])
    print(f"\n结果已保存到 {RESULT_FILE}")


def main():
    images = list_images()
    if not images:
        print(f"在 {SAVE_DIR}/ 下未找到带元数据的图片")
        print("请先运行 合流区查找.py 生成图片")
        return

    print(f"找到 {len(images)} 张图片:\n")
    for i, (f, _) in enumerate(images):
        print(f"  [{i}] {f}")

    print(f"\n  [all] 测量全部图片")
    choice = input("\n输入编号选择图片(或输入 all): ").strip().lower()

    if choice == 'all':
        targets = images
    else:
        try:
            idx = int(choice)
            targets = [images[idx]]
        except (ValueError, IndexError):
            print("无效选择")
            return

    results = []
    for filename, json_path in targets:
        meta = load_meta(json_path)
        image_path = os.path.join(SAVE_DIR, filename)
        print(f"\n--- {filename} ---")
        print(f"  名称: {meta['name']}")
        print(f"  分辨率: {meta['resolution_m_per_px']} m/px")

        result = measure(image_path, meta)
        if result:
            result['filename'] = filename
            result['name'] = meta['name']
            results.append(result)
        else:
            print("  未保存，跳过")

    if results:
        save_results(results)
    else:
        print("\n没有保存的结果")


if __name__ == '__main__':
    main()
