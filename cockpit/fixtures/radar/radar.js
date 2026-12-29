// The fixture panel of the fake "beta" addon: counts how often the cockpit told it that it was shown.
const section = document.querySelector('section[data-surface="radar"]');
section.dataset.opened = "0";
section.addEventListener("pronis:panel-open", () => {
  section.dataset.opened = String(Number(section.dataset.opened) + 1);
});
