/*
 * One shared tooltip for elements with data-tooltip. It appears at once on hover
 * and keyboard focus. The text must also be available elsewhere, for touch input.
 */
let tooltip;
let anchor = null;

function hide() {
  anchor?.removeAttribute('aria-describedby');
  anchor = null;
  tooltip.hidden = true;
}

function position() {
  if (!anchor?.isConnected) return hide();
  const zoom = parseFloat(getComputedStyle(document.documentElement).zoom) || 1;
  tooltip.style.maxWidth = `${Math.min(340, (innerWidth - 16) / zoom)}px`;
  const box = anchor.getBoundingClientRect();
  const size = tooltip.getBoundingClientRect();
  const below = box.bottom + 6 + size.height <= innerHeight - 8;
  tooltip.style.left = `${Math.max(8, Math.min(box.left, innerWidth - size.width - 8)) / zoom}px`;
  tooltip.style.top = `${Math.max(8, below ? box.bottom + 6 : box.top - size.height - 6) / zoom}px`;
}

function show(element) {
  if (document.querySelector('dialog[open]')) return;
  hide();
  anchor = element;
  anchor.setAttribute('aria-describedby', tooltip.id);
  tooltip.textContent = anchor.dataset.tooltip;
  tooltip.hidden = false;
  position();
}

export function bindTooltips() {
  tooltip = document.createElement('div');
  tooltip.id = 'tooltip';
  tooltip.className = 'tooltip';
  tooltip.setAttribute('role', 'tooltip');
  tooltip.hidden = true;
  document.body.append(tooltip);

  const find = event => event.target.closest?.('[data-tooltip]');
  document.addEventListener('pointerover', event => {
    const element = event.pointerType !== 'touch' && find(event);
    if (element && element !== anchor) show(element);
  });
  document.addEventListener('pointerout', event => {
    if (anchor && find(event) === anchor && !anchor.contains(event.relatedTarget)) hide();
  });
  document.addEventListener('focusin', event => {
    const element = find(event);
    if (element?.matches(':focus-visible')) show(element);
  });
  document.addEventListener('focusout', event => { if (event.target === anchor) hide(); });
  document.addEventListener('click', hide);
  document.addEventListener('keydown', event => { if (event.key === 'Escape') hide(); });
  window.addEventListener('resize', hide);
  window.addEventListener('hashchange', hide);
  document.addEventListener('scroll', () => { if (anchor) position(); }, true);
  // Polling redraws the content; a new element under the pointer shows its text again.
  new MutationObserver(() => { if (anchor && !anchor.isConnected) hide(); })
    .observe(document.getElementById('content'), {childList: true, subtree: true});
}
