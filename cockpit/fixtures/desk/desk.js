// The fixture panel of the fake "gamma" addon: a second addon with a panel, for the two-press legs.
const section = document.querySelector('section[data-surface="desk"]');
section.dataset.opened = "0";
section.addEventListener("pronis:panel-open", () => {
  section.dataset.opened = String(Number(section.dataset.opened) + 1);
});
