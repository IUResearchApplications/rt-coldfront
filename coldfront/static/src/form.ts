// SPDX-FileCopyrightText: (C) ColdFront Authors
//
// SPDX-License-Identifier: AGPL-3.0-or-later

import $ from 'jquery';

export function initForm(): void {
  $(document).on('click', '#form_reset_button', function () {
    resetForm($('#filter_form'));
  });

  const forms = [
    ['selectAll', 'attributeform-'],
    ['selectAllAllocations', 'allocationform-'],
    ['selectAll', 'userform-'],
    ['selectAll', 'users'],
    ['selectAll', 'noteform-'],
    ['selectAll', 'grantform-'],
    ['selectAll', 'pubform-'],
    ['selectAll', 'grantdownloadform-'],
  ];
  for (const [selectAllId, prefix] of forms) {
    $('#' + selectAllId).on('click', function () {
      $("input[name^='" + prefix + "']")
        .not(':disabled')
        .prop('checked', $(this).prop('checked'));
    });

    $("input[name^='" + prefix + "']").on('click', function () {
      const id = $(this).attr('id');
      if (id != selectAllId) {
        $('#' + selectAllId).prop('checked', false);
      }
    });
  }
}

function resetForm($form: JQuery) {
  $form
    .find('input:text, input:password, input:file, select, textarea')
    .val('');
  $form
    .find('input:radio, input:checkbox')
    .prop('checked', false)
    .prop('selected', false);
}
