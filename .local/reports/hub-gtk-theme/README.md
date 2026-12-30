# Native GTK4 Hub theme

![Synthetic Planner conversation in the GTK client](hub.png)

The [website tokens](../hub-visual-language/README.md) from dashboard chat (`01ddc688`) now style the standalone GTK client. The stylesheet stays in `cointos/hub.py` because the desktop installer copies that file alone. The canvas gradient ends in opaque `#fff9f5` because GTK’s Cairo renderer interpolates a transparent stop through gray.

The roster uses square initials, state dots and a 5px selection rule. Paper and charcoal message cards have 4px hard shadows. GTK keeps the selectable route and timestamp above the message so third-party exchanges remain explicit. The native client shows attachment counts rather than links or quoted previews, so those web-only colors have no corresponding widgets.

## Verification

- [Compile and pytest log](test.log): 11 passed, including the GTK conversation test under Xvfb with stylesheet parsing checked. Two aiohttp warnings come from channel test fixtures.
- [Pixel checks](render.log): the private 1024×768 Xvfb render uses GTK 4.14 with Cairo and synthetic agents. The [fixture](capture.py) launches the normal application startup with network operations replaced. It checks for token colors in each region of the captured image. The screenshot shows a focused draft, not a sent message.

From the repository root with the project Python 3.12 virtual environment active and system GTK4, PyGObject, Pillow and Xvfb available:

```sh
d=.local/reports/hub-gtk-theme
bash "$d/check.sh" >"$d/test.log" 2>&1
bash "$d/render.sh" >"$d/render.log" 2>&1
```

No installation or service restart was performed.
