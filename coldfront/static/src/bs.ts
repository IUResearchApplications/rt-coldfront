import { Collapse, Tooltip, Popover } from 'bootstrap';
void Collapse;
import { getElementsByQuery } from './util';

export function initTooltips() {
  for (const tooltip of getElementsByQuery('[data-bs-toggle="tooltip"]')) {
    new Tooltip(tooltip, { container: 'body' });
  }
}

export function initPopovers() {
  for (const popover of getElementsByQuery('[data-bs-toggle="popover"]')) {
    new Popover(popover);
  }
}

export function initBootstrap(): void {
  for (const func of [initTooltips, initPopovers]) {
    func();
  }
}
