// DineSmart admin panel: the filters above each list work as dropdowns.
// Django puts the filters in a side panel; admin.css moves them above the
// list, and this file makes each one open and close like a menu.
'use strict';

document.addEventListener('DOMContentLoaded', () => {
  const bar = document.getElementById('changelist-filter');
  if (!bar) return;

  const menus = [...bar.querySelectorAll('details')];

  menus.forEach((menu) => {
    // Start closed (Django remembers them as open)
    menu.removeAttribute('open');

    // Show the chosen value on the button, e.g. "Status: Pending"
    const summary = menu.querySelector('summary');
    const raw = menu.dataset.filterTitle;
    const title = raw.charAt(0).toUpperCase() + raw.slice(1);
    const choices = [...menu.querySelectorAll('li')];
    const chosen = menu.querySelector('li.selected');
    const label = document.createElement('span');
    if (chosen && choices.indexOf(chosen) > 0) {
      label.textContent = `${title}: ${chosen.textContent.trim()}`;
      menu.classList.add('ds-filter-active');
    } else {
      label.textContent = title;
    }
    summary.replaceChildren(label);

    // Only one menu open at a time
    menu.addEventListener('toggle', () => {
      if (menu.open) menus.forEach((other) => { if (other !== menu) other.open = false; });
    });
  });

  // Close on a click outside, or with the Escape key
  document.addEventListener('click', (e) => {
    if (!bar.contains(e.target)) menus.forEach((menu) => { menu.open = false; });
  });
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    const open = menus.find((menu) => menu.open);
    if (open) {
      open.open = false;
      open.querySelector('summary').focus();
    }
  });
});
