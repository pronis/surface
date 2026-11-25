# Cyberpunk theme (cool green)

The existing violet/magenta `cyberpunk` theme becomes Synthwave. This plan defines the new Cyberpunk: a cool green on a blue-black ground.

## 1. What the genre's palettes are

What the sources show, and how thin it is:

- The Matrix tints the simulation green and the real world blue; the green "reflects the tint of early monochrome computer monitors" ([Wikipedia, The Matrix, production design](https://en.wikipedia.org/wiki/The_Matrix)). The digital rain is described as resembling "older generation green screen displays of monochrome phosphorescent computer monitors", and Ghost in the Shell is called a strong influence ([Wikipedia, Matrix digital rain](https://en.wikipedia.org/wiki/Matrix_digital_rain)). Community hex for the rain is `#00FF41` (e.g. a [CodePen rain demo](https://codepen.io/VoXelo/pen/bNbJyzE)); I found no production-confirmed value.
- Named editor themes with hex from their repos or docs: the Base16 "Cyberpunk" scheme ([chromata source](https://docs.rs/crate/chromata/1.0.0/source/src/base16/cyberpunk.rs)): bg `#000000`, fg `#dcdccc`, green `#61ce3c`, cyan `#93e0e3`, keyword pink `#ff1493`, yellow `#ffff00`, red `#ff0000`. Hardhacker ([repo](https://github.com/hardhackerlabs/themes)): bg `#282433`, green `#b1f2a7`, cyan `#b3f4f3`, pink-red `#e965a5`, yellow `#ebde76`; it deliberately lowers saturation because full neon is hard on the eyes for long sessions and targets WCAG AA. Hacker Theme in a [VS Code pack](https://github.com/CodewithEvilxd/VSCode-Ultimate-Themes-Pack): `#000000` with `#00ff00` text.
- Cyberpunk 2077's own UI hex values: not found in any source I could open (the [HUD Painter wiki page](https://wiki.redmodding.org/cyberpunk-2077-modding/modding-guides/hud-painter-resource) names palette slots without values). Third-party palette sites list cyan `#00F0FF`, yellow `#FFEF00`, hot pink `#FF2079`; unverified, so I do not rely on them.

Pattern across these: near-black ground, one dominant green, a cyan or pink as the rare second neon, yellow/red for status.

**Direction chosen (my choices, not from a source):**

- Ground: blue-teal black (`#040a0c`, `#0b1618`), not pure black and not green-tinted, so the green glows against a cool field (the Matrix's cool-vs-warm tint logic).
- Accent: a green-cyan, hue 160 (`0, 240, 160`): between phosphor green (hue ~135) and cyan, so it reads cool rather than "hacker lime".
- Structure (`--line`, `--frame`, `--hair`, `--head`, layers) is the same green at low alpha over the teal-black ground.
- Second neon is kept sparing: the default blue (info) and violet (thinking) are left alone; hot red-pink carries errors.

**Keeping meanings apart:**

- `--green` (success) moves to a yellow-leaning lime, hue 95, 65 degrees from the accent at 160. The default green (hue 142) is only 18 degrees from the new accent and would blur success into idle.
- `--st-up` (status word painted on `--bg`) follows the lime as well, for the same reason.
- `--amber` stays a true amber (hue 45), 50 degrees from the lime, so warnings do not read as success.
- `--red` goes slightly pink-leaning (`255, 70, 90`) to match the genre, still red enough for errors; `--violet` and `--blue` untouched.

## 2. CSS

```css
html[data-theme="cyberpunk"] {
  --bg: #040a0c;
  --panel: #0b1618;
  --line: #1d3b38;
  --ink: #d6f7e6;
  --dim: #8aaea3;
  --layer-1: rgba(11, 22, 24, 0.92);
  --layer-2: rgba(0, 255, 170, 0.06);
  --layer-3: rgba(0, 255, 170, 0.12);
  --hair: rgba(0, 255, 170, 0.28);
  --teal: 0, 240, 160;
  --amber: 255, 190, 0;
  --green: 140, 255, 60;
  --red: 255, 70, 90;
  --st-up: #8cff3c;
  --frame: rgba(0, 240, 160, 0.45);
  --head: rgba(0, 240, 160, 0.1);
  --shade: rgba(0, 0, 0, 0.65);
}
```

`--st-up` is an extra token, not in the requested list: the default is a literal `#4ade80`, not derived from `--green`. `--st-impaired` and `--st-absent` already match amber and red closely and are left. `--chip-bad-ink`, `--approve-ink`, `--deny-ink` keep their dark-theme defaults. Not checked: glow shadows (`--live` and friends) derive from the channels, so they follow automatically, but I did not view the theme on the page.

## 3. Contrast (WCAG 2, script output)

Script: `python3` with sRGB relative luminance; `--layer-1` composited over `--bg`. Accents measured on `--panel`.

```
ink/bg                 17.37:1  min 4.5  PASS
ink/panel              16.03:1  min 4.5  PASS
dim/panel               7.59:1  min 4.5  PASS
dim/layer-1 over bg     7.65:1  min 4.5  PASS
teal/panel             12.23:1  min 3  PASS
green/panel            14.43:1  min 3  PASS
amber/panel            11.05:1  min 3  PASS
red/panel               5.49:1  min 3  PASS
hue teal 160 green 95 amber 45 red 354 diff teal-green 65
```

## 4. Name check

Display name stays "Cyberpunk" (`data-theme="cyberpunk"`); the old block is renamed Synthwave by the other agent.
