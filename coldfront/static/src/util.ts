// SPDX-FileCopyrightText: (C) ColdFront Authors
//
// SPDX-License-Identifier: AGPL-3.0-or-later

export function getCookie(name: string) {
  let cookieValue = '';
  if (document.cookie && document.cookie !== '') {
    const cookies = document.cookie.split(';');
    for (const cookie of cookies) {
      const trimmed = cookie.trim();
      // Does this cookie string begin with the name we want?
      if (trimmed.substring(0, name.length + 1) === name + '=') {
        cookieValue = decodeURIComponent(trimmed.substring(name.length + 1));
        break;
      }
    }
  }
  return cookieValue;
}

/**
 * Returns all HTML elements matching the given CSS query selector
 * @param query - CSS query selector string
 * @param container - Optional container to search within (defaults to document)
 */
export function getElementsByQuery(
  query: string,
  container: Document | HTMLElement = document
): NodeListOf<HTMLElement> {
  return container.querySelectorAll<HTMLElement>(query);
}
