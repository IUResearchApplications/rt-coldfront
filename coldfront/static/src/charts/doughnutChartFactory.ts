// SPDX-FileCopyrightText: (C) ColdFront Authors
//
// SPDX-License-Identifier: AGPL-3.0-or-later

import { Chart } from './register';
import type { LegendItem } from 'chart.js';
import { getHoverColor } from 'chart.js/helpers';

const LABEL_FONT = 'bold 13px sans-serif';
const LABEL_HEIGHT = 13;
const ARC_EDGE_GAP = 2;
const OUTSIDE_LABEL_GAP = 12;
const LEADER_TEXT_GAP = 3;
const LEADER_LINE_WIDTH = 1.5;
const OUTSIDE_LABEL_COLOR = '#333';
const FALLBACK_COLOR = '#999';

interface ArcGeometry {
  x: number;
  y: number;
  innerRadius: number;
  outerRadius: number;
  startAngle: number;
  endAngle: number;
}

interface LabelBox {
  x: number;
  y: number;
  width: number;
  height: number;
}

interface OutsideLabel {
  text: string;
  color: string;
  align: CanvasTextAlign;
  textX: number;
  box: LabelBox;
  arcX: number;
  arcY: number;
  outerRadius: number;
}

interface DoughnutChartOptions {
  radius: string | number;
  cutout: string | number;
}

export interface DoughnutChartConfig {
  title?: string;
  labels: string[];
  values: number[];
  backgroundColors: string[];
  cutout?: string | number;
  radius?: string | number;
  borderColor?: string;
  borderWidth?: number;
  urls?: (string | null | undefined)[];
}

const centerTextPlugin = {
  id: 'centerText',
  beforeDraw(chart: Chart): void {
    const configType = (chart.config as unknown as { type: string }).type;
    if (configType !== 'doughnut') return;

    const { ctx, chartArea } = chart;
    const centerX = chartArea.left + chartArea.width / 2;
    const centerY = chartArea.top + chartArea.height / 2;

    const chartOptions = chart.options as unknown as DoughnutChartOptions;
    const cutout = chartOptions.cutout || '50%';
    let cutoutRatio: number;
    if (typeof cutout === 'string') {
      cutoutRatio = parseFloat(cutout) / 100;
    } else {
      cutoutRatio = cutout;
    }
    const radius = Math.min(chartArea.width, chartArea.height) / 2;
    const innerRadius = radius * cutoutRatio;

    const text = (chart.config.options as unknown as { centerText?: string })
      .centerText;
    if (!text) return;
    let fontSize = Math.min(18, Math.floor(innerRadius * 0.35));
    const maxWidth = innerRadius * 1.2;

    ctx.save();
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillStyle = '#333';
    ctx.font = `bold ${fontSize}px sans-serif`;

    const measuredWidth = ctx.measureText(text).width;
    if (measuredWidth > maxWidth) {
      fontSize = Math.max(
        12,
        Math.floor(fontSize * (maxWidth / measuredWidth))
      );
      ctx.font = `bold ${fontSize}px sans-serif`;
    }

    ctx.fillText(text, centerX, centerY);
    ctx.restore();
  },
};

// Returns the final (post-animation) geometry of an arc element so label
// placement stays stable while the chart animates.
function getArcGeometry(element: unknown): ArcGeometry | null {
  const arc = element as {
    getProps?: (props: string[], final: boolean) => ArcGeometry;
  };
  if (typeof arc.getProps !== 'function') {
    return null;
  }
  return arc.getProps(
    ['x', 'y', 'innerRadius', 'outerRadius', 'startAngle', 'endAngle'],
    true
  );
}

function formatPercentage(value: number, total: number): string {
  const percent = (value / total) * 100;
  if (percent > 0 && percent < 0.05) {
    return '<0.1%';
  }
  return percent.toFixed(1) + '%';
}

// Push overlapping outside labels apart vertically, then clamp them to the
// chart area.
function resolveOverlaps(
  labels: OutsideLabel[],
  top: number,
  bottom: number
): void {
  const MIN_GAP = 3;
  for (let iteration = 0; iteration < 20; iteration++) {
    let moved = false;
    for (let i = 0; i < labels.length; i++) {
      for (let j = i + 1; j < labels.length; j++) {
        const a = labels[i].box;
        const b = labels[j].box;
        const overlapX =
          Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x);
        const overlapY =
          Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y);
        if (overlapX > 0 && overlapY > 0) {
          const shift = overlapY / 2 + MIN_GAP / 2;
          const aOnTop = a.y <= b.y;
          a.y += aOnTop ? -shift : shift;
          b.y += aOnTop ? shift : -shift;
          moved = true;
        }
      }
    }
    if (!moved) {
      break;
    }
  }
  for (const label of labels) {
    label.box.y = Math.max(
      top,
      Math.min(bottom - label.box.height, label.box.y)
    );
  }
}

const percentagePlugin = {
  id: 'percentageLabels',
  afterDraw(chart: Chart): void {
    const configType = (chart.config as unknown as { type: string }).type;
    if (configType !== 'doughnut') return;

    const meta = chart.getDatasetMeta(0);
    const dataset = chart.data.datasets[0];
    if (!dataset) return;
    const values = dataset.data as number[];
    const bgColors = Array.isArray(dataset.backgroundColor)
      ? (dataset.backgroundColor as string[])
      : [];
    const visibleTotal = values.reduce(
      (sum, val, i) => (chart.getDataVisibility(i) ? sum + val : sum),
      0
    );
    if (visibleTotal <= 0) return;

    const { ctx, chartArea } = chart;
    ctx.save();
    ctx.font = LABEL_FONT;
    ctx.textBaseline = 'middle';

    // All percentages are drawn outside the ring with leader lines so they
    // never overlap each other and never sit on light-colored slices.
    const outsideLabels: OutsideLabel[] = [];

    for (let i = 0; i < meta.data.length; i++) {
      if (!chart.getDataVisibility(i)) continue;
      if (values[i] === 0) continue;

      const arc = getArcGeometry(meta.data[i]);
      if (!arc) continue;

      const midAngle = (arc.startAngle + arc.endAngle) / 2;
      const text = formatPercentage(values[i], visibleTotal);
      const textWidth = ctx.measureText(text).width;
      const direction: 1 | -1 = Math.cos(midAngle) >= 0 ? 1 : -1;
      const textX =
        arc.x + Math.cos(midAngle) * (arc.outerRadius + OUTSIDE_LABEL_GAP);
      outsideLabels.push({
        text,
        color: bgColors[i] ?? FALLBACK_COLOR,
        align: direction === 1 ? 'left' : 'right',
        textX,
        box: {
          x: direction === 1 ? textX : textX - textWidth,
          y:
            arc.y +
            Math.sin(midAngle) * (arc.outerRadius + OUTSIDE_LABEL_GAP) -
            LABEL_HEIGHT / 2,
          width: textWidth,
          height: LABEL_HEIGHT,
        },
        arcX: arc.x,
        arcY: arc.y,
        outerRadius: arc.outerRadius,
      });
    }

    resolveOverlaps(outsideLabels, chartArea.top, chartArea.bottom);

    ctx.lineWidth = LEADER_LINE_WIDTH;
    for (const label of outsideLabels) {
      const textY = label.box.y + label.box.height / 2;
      const angle = Math.atan2(textY - label.arcY, label.textX - label.arcX);
      const startX =
        label.arcX + Math.cos(angle) * (label.outerRadius + ARC_EDGE_GAP);
      const startY =
        label.arcY + Math.sin(angle) * (label.outerRadius + ARC_EDGE_GAP);
      const gapX = label.textX - startX;
      const gapY = textY - startY;
      const length = Math.hypot(gapX, gapY);
      let endX = label.textX;
      let endY = textY;
      if (length > LEADER_TEXT_GAP) {
        endX = label.textX - (gapX / length) * LEADER_TEXT_GAP;
        endY = textY - (gapY / length) * LEADER_TEXT_GAP;
      }
      ctx.strokeStyle = label.color;
      ctx.beginPath();
      ctx.moveTo(startX, startY);
      ctx.lineTo(endX, endY);
      ctx.stroke();

      ctx.fillStyle = OUTSIDE_LABEL_COLOR;
      ctx.textAlign = label.align;
      ctx.fillText(label.text, label.textX, textY);
    }

    ctx.restore();
  },
};

function generateLegendLabels(chart: Chart): LegendItem[] {
  const dataset = chart.data.datasets[0];
  const values = dataset.data as number[];
  const bgColors = dataset.backgroundColor as string[];
  return chart.data.labels!.map((label, i) => ({
    text: `${label} (${values[i]})`,
    fillStyle: bgColors[i],
    hidden: !chart.getDataVisibility(i),
    index: i,
  }));
}

export function createDoughnutChart(
  canvas: HTMLCanvasElement,
  config: DoughnutChartConfig
): Chart {
  const urls = config.urls ?? [];
  const hasUrl = (index: number): boolean => Boolean(urls[index]);
  const borderColor = config.borderColor
    ? config.backgroundColors.map(() => config.borderColor!)
    : config.backgroundColors.map((color) => color + '80');

  const chart = new Chart(canvas, {
    type: 'doughnut',
    data: {
      labels: config.labels,
      datasets: [
        {
          data: config.values,
          backgroundColor: config.backgroundColors,
          borderColor: borderColor,
          borderWidth: config.borderWidth ?? 1,
          // Only slices with a drill-down URL react to hover; inert slices
          // keep their base colors so hover does not imply clickability.
          // Clickable slices also get a pointer cursor (see onHover below).
          hoverBackgroundColor: (ctx: { dataIndex: number }) =>
            hasUrl(ctx.dataIndex)
              ? getHoverColor(config.backgroundColors[ctx.dataIndex])
              : config.backgroundColors[ctx.dataIndex],
          hoverBorderColor: (ctx: { dataIndex: number }) =>
            hasUrl(ctx.dataIndex)
              ? getHoverColor(borderColor[ctx.dataIndex])
              : borderColor[ctx.dataIndex],
        },
      ],
    },
    options: {
      radius: config.radius ?? '80%',
      cutout: config.cutout ?? '65%',
      responsive: true,
      maintainAspectRatio: false,
      devicePixelRatio: window.devicePixelRatio || 1,
      centerText: config.title ?? '',
      onClick: (
        event: {
          native?: { ctrlKey: boolean; metaKey: boolean; shiftKey: boolean };
        },
        elements: { index: number }[]
      ) => {
        const element = elements[0];
        if (!element) {
          return;
        }
        const url = urls[element.index];
        if (!url) {
          return;
        }
        const nativeEvent = event.native;
        if (
          nativeEvent &&
          (nativeEvent.ctrlKey || nativeEvent.metaKey || nativeEvent.shiftKey)
        ) {
          window.open(url, '_blank', 'noopener');
        } else {
          window.location.assign(url);
        }
      },
      onHover: (
        event: { native?: { target: HTMLCanvasElement } },
        elements: { index: number }[]
      ) => {
        const nativeEvent = event.native;
        if (nativeEvent) {
          nativeEvent.target.style.cursor =
            elements.length > 0 && hasUrl(elements[0].index)
              ? 'pointer'
              : 'default';
        }
      },
      plugins: {
        tooltip: {
          enabled: false,
        },
        legend: {
          position: 'bottom',
          labels: {
            generateLabels: generateLegendLabels,
          },
        },
        title: {
          display: false,
        },
      },
    } as unknown as Record<string, unknown>,
    plugins: [centerTextPlugin, percentagePlugin],
  });

  return chart;
}
