/**
 * Leaflet 轨迹图封装（docs/01 §2：轨迹地图采用 Leaflet〔D-01〕）。
 *
 * 当前阶段边界：
 *  - 只绘制后端返回的轨迹点连线，不在前端做坐标变换、抽稀或统计；
 *  - ⚠待验证：底图瓦片服务未接入。底图供应商需满足国内可用性与合规要求（见 docs/01 §2 D-01），
 *    因此默认 basemapUrl=null，仅在中性底色上画轨迹线，不加载任何第三方瓦片；
 *    接入前不得硬编码任何瓦片地址或密钥。
 *  - 无轨迹点时展示显式空态，不绘制示例坐标。
 */
import { useEffect, useMemo, useRef } from 'react';
import * as L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import EmptyState from '../components/EmptyState';
import type { TrackPoint } from '../api/types';
import { useChartPalette } from '../theme/useChartPalette';
import { useI18n } from '../i18n';

export interface TrackMapProps {
  /** 后端 /activities/{id}/streams 返回的采样点（lat/lon 可空） */
  points?: TrackPoint[];
  height?: number | string;
  /** ⚠待验证：底图 URL 未确认，传入前须先完成合规与可用性验证 */
  basemapUrl?: string | null;
  /** 轨迹线颜色，默认取当前主题的强调色 */
  color?: string;
  className?: string;
}

const DEFAULT_ZOOM = 13;
const EMPTY_POINTS: TrackPoint[] = [];

function toLatLngs(points: TrackPoint[]): L.LatLngTuple[] {
  const coords: L.LatLngTuple[] = [];
  for (const point of points) {
    if (typeof point.lat === 'number' && typeof point.lon === 'number') {
      coords.push([point.lat, point.lon]);
    }
  }
  return coords;
}

export default function TrackMap({
  points = EMPTY_POINTS,
  height = 320,
  basemapUrl = null,
  color,
  className = '',
}: TrackMapProps) {
  const { t } = useI18n();
  const palette = useChartPalette();
  const lineColor = color ?? palette.accent;
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<L.Map | null>(null);
  // 无坐标点 -> 不渲染地图容器、不加载 Leaflet 底图
  const coords = useMemo(() => toLatLngs(points), [points]);
  const hasTrack = coords.length > 0;

  // 初始化 / 销毁地图实例（底图按需加载）
  useEffect(() => {
    const element = containerRef.current;
    if (!element) return;

    const map = L.map(element, {
      zoomControl: false,
      attributionControl: basemapUrl !== null,
      scrollWheelZoom: false,
      dragging: true,
      center: [0, 0],
      zoom: 2,
    });
    mapRef.current = map;

    if (basemapUrl) {
      // ⚠待验证：瓦片地址一经确认后在此接入；未确认前保持无底图。
      L.tileLayer(basemapUrl, { maxZoom: 19 }).addTo(map);
    }

    // 容器布局完成后校正尺寸，避免首次渲染出现灰块
    const frame = window.requestAnimationFrame(() => map.invalidateSize());

    return () => {
      window.cancelAnimationFrame(frame);
      map.remove();
      mapRef.current = null;
    };
  }, [basemapUrl, hasTrack]);

  // 绘制轨迹线（数据变化时重绘）
  useEffect(() => {
    const map = mapRef.current;
    if (!map) return;

    if (!hasTrack) {
      map.setView([0, 0], 2);
      return;
    }

    const line = L.polyline(coords, {
      color: lineColor,
      weight: 3,
      opacity: 0.9,
      lineJoin: 'round',
    }).addTo(map);

    // 起点/终点标记：只表达方向，不弹出坐标，避免在界面上暴露精确位置。
    const start = L.circleMarker(coords[0]!, {
      radius: 5,
      color: palette.success,
      weight: 2,
      fillColor: palette.success,
      fillOpacity: 0.9,
    }).addTo(map);
    const end = L.circleMarker(coords[coords.length - 1]!, {
      radius: 5,
      color: palette.danger,
      weight: 2,
      fillColor: palette.danger,
      fillOpacity: 0.9,
    }).addTo(map);

    map.fitBounds(line.getBounds(), { padding: [20, 20], maxZoom: DEFAULT_ZOOM });

    return () => {
      map.removeLayer(line);
      map.removeLayer(start);
      map.removeLayer(end);
    };
  }, [coords, hasTrack, lineColor, palette]);

  return (
    <div className={className} style={{ height }}>
      {hasTrack ? (
        <div ref={containerRef} className="h-full w-full rounded-card" aria-label={t('trackMap.aria')} />
      ) : (
        <EmptyState
          title={t('trackMap.emptyTitle')}
          description={t('trackMap.emptyDescription')}
          hint="GET /api/v1/activities/{id}/streams"
          compact
        />
      )}
    </div>
  );
}


