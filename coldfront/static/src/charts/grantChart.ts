// SPDX-FileCopyrightText: (C) ColdFront Authors
//
// SPDX-License-Identifier: AGPL-3.0-or-later

import { renderChart, ColorPalette } from './data';
import { Chart } from './register';
import type { ChartData, ChartDataItem } from './data';

export function initGrantChart(): void {
  renderChart('grant-summary-chart', createGrantChart);
}

function createGrantChart(
  canvas: HTMLCanvasElement,
  chartData: ChartData
): void {
  const borderColor = ColorPalette.PRIMARY.map((color) => color + '80');
  new Chart(canvas, {
    type: 'doughnut',
    data: {
      labels: chartData.data.map((row: ChartDataItem) => row.name),
      datasets: [
        {
          data: chartData.data.map((row: ChartDataItem) => row.total),
          backgroundColor: ColorPalette.PRIMARY,
          borderColor: borderColor,
          borderWidth: 1,
          hoverBackgroundColor: ColorPalette.PRIMARY,
          hoverBorderColor: borderColor,
        },
      ],
    },
    options: {
      radius: '60%',
      responsive: true,
      plugins: {
        legend: {
          position: 'bottom',
        },
        title: {
          display: false,
        },
      },
    },
  });
}
