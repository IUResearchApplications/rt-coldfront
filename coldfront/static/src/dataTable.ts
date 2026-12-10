// SPDX-FileCopyrightText: (C) ColdFront Authors
//
// SPDX-License-Identifier: AGPL-3.0-or-later

import DataTable from 'datatables.net-bs5';

function createDataTables(selector: string, pageLength: number): void {
  const tables = document.querySelectorAll<HTMLTableElement>(
    `div.table-responsive > ${selector}`
  );
  for (const table of tables) {
    new DataTable(table, {
      pageLength,
      orderClasses: false,
      order: [[1, 'desc']],
      retrieve: true,
    });
  }
}

export function initDataTable(): void {
  createDataTables('table.datatable', 10);
  createDataTables('table.datatable-long', 50);
}
