// SPDX-FileCopyrightText: (C) ColdFront Authors
//
// SPDX-License-Identifier: AGPL-3.0-or-later

import $ from 'jquery';
import select2 from 'select2';

// Select2's UMD build exports a factory in its CommonJS branch rather than
// registering itself on import. Invoke it against the bundled jQuery instance
// so that exactly one jQuery gets the select2 plugin (see
// https://stackoverflow.com/a/79756470 for the failure mode this avoids).
(select2 as unknown as (root: unknown, jQuery?: unknown) => void)($);

export function initSelect2(): void {
  $('.fos-select2').select2({
    placeholder: 'Select a fos',
  });
}
