# Holes Fixer – OrcaSlicer-Plugin

Findet in den Objekten auf der Platte runde Löcher, deren Decke in der aktuellen Lage
kritisch überhängt (klassisch: waagerechte Bohrung). Wo Platz ist, formt es das Dach druckbar um:
**Teardrop**, **gekappter Teardrop** oder **flaches Dach**. Das Ergebnis ist eine Projektkopie
`<Projektname>_holes fixed.3mf`: Jede betroffene Platte kommt dort als **Kopie** hinzu, mit allen
Teilen an derselben Stelle; die Originalplatten bleiben unverändert. Am Ende zeigt ein Bericht, was
angepasst wurde und welche Löcher warum nicht.

Getestet gegen OrcaSlicer **2.5.2** (macOS, Python-Plugin-System, gebündeltes CPython 3.12).

## Installation

1. Wheel bauen (oder fertiges `dist/holes_fixer-<version>-py3-none-any.whl` nehmen):
   ```bash
   python3.12 -m pip install build && python3.12 -m build --wheel
   ```
2. OrcaSlicer → **Plugins** → Dropdown neben „Browse plugins“ → **Install local plugin** →
   `dist/holes_fixer-<version>-py3-none-any.whl` wählen.
   War vorher „Hole-Roof-Fixer“ installiert: dieses Plugin deinstallieren (anderer Paketname).
3. Beim ersten Laden installiert Orca die Abhängigkeiten `numpy` und `manifold3d` (über das
   gebündelte `uv`, einmalig Internet nötig).
4. Starten: Reiter **„Holes Fixer“** im Orca-Hauptfenster (neben Vorbereiten/Vorschau).
   Alternativ wie bisher: Plugins-Dialog → „Holes Fixer“ (Script) → ▶.

### Berechtigung

| Berechtigung | Wert | Wozu |
|---|---|---|
| `threading` | – | Rechen-Thread für den Reiter (Analyse, Vorschau, Anpassen laufen im Hintergrund). |
| `process` | `['open', '-a', '<OrcaSlicer.app>', '<plugin>/work/<Projektname>_holes fixed.3mf']` | Das erzeugte Projekt an das laufende Orca übergeben (wie OrcaCAD). |

Orca vergleicht Prozessaufrufe exakt, der Dateiname hängt vom Projekt ab. Orca fragt deshalb beim
ersten Öffnen **je Projekt einmal** nach (bei Fallback A ebenso für den STL-Aufruf).

Alle Dateien (Projektkopie, Ergebnis, ggf. STL) liegen im Plugin-Ordner unter
`~/Library/Application Support/OrcaSlicer/orca_plugins/<plugin>/work/`. Dieser Bereich liegt in
Orcas Datenordner und braucht keine Dateiberechtigung.

## Ablauf

1. Beim Start exportiert das Plugin das aktuelle Projekt (`Plater.export_3mf_copy`) und
   analysiert die Objekte der **aktuellen Platte** (umschaltbar auf „alle Platten“).
2. Die Tabelle zeigt pro kritischem Loch:
   - Objekt, Durchmesser, Achsrichtung, Durchgang oder Sackloch mit Tiefe und Überhangwinkel,
   - eine **Formauswahl** (Teardrop / gekappt / flach): Jede Form wird für das Loch einzeln geprüft;
     nicht machbare sind ausgegraut, mit knappem Grund („bricht durch“, „Wand zu dünn“),
   - eine kleine Querschnittskizze der gewählten Form.

   Vorgewählt ist die bevorzugte Form aus den Einstellungen bzw. die nächste machbare. Alle
   anpassbaren Löcher sind angehakt.
3. **3D-Vorschau** rechts: Zeile anklicken. Gezeigt wird das **ganze Teil**, **Vorher** und
   **Nachher** (mit der gewählten Form; gewähltes Loch blau). Die Ansicht
   startet an der Lochmündung, aus einer Richtung, aus der das Loch frei zu sehen ist (keine
   anderen Teile davor); herauszoomen zeigt das ganze Teil. **Schnitt** schneidet das Teil zusätzlich
   längs durch die Lochachse auf. Ziehen dreht, Mausrad zoomt, Doppelklick setzt zurück.
4. **Ausgewählte anpassen**: Das Plugin prüft den Platz für jedes Loch mit der gewählten Form noch
   einmal gegen den Zwischenstand (andere neue Dächer) und führt dann die Booleans aus.
5. **Weg B (Standard):** Es kopiert das Projekt nach `<Projektname>_holes fixed.3mf` (Titel
   ebenso; ungespeichertes Projekt: `Projekt_holes fixed.3mf`) und hängt für **jede Platte, auf der sich ein
   Teil geändert hat, eine Kopie dieser Platte** an („Holes Fixer – Platte n“). Die Kopie enthält
   alle Teile der Quellplatte an derselben Stelle: angepasste mit neuer Geometrie und „(Holes
   Fixer)“ im Namen, alle anderen unverändert. Plattenspezifische Einstellungen werden
   übernommen. Die vorhandenen Platten bleiben unverändert. Danach öffnet es die Kopie mit `open -a`.
   - Ist in Orca **„Einzelinstanz“ aus**, öffnet die Kopie in einem *neuen Orca-Fenster*. Dein
     offenes Projekt bleibt unangetastet.
   - Ist Einzelinstanz an, fragt Orca, ob die Datei als Projekt geöffnet werden soll. Dabei wird
     das offene Projekt ersetzt, der Undo-Verlauf geht verloren, und das Projekt heißt danach
     `<Projektname>_holes fixed`.
6. **Weg A (Fallback):** Wenn der Export oder der Umbau scheitert, kommen die korrigierten Objekte
   als STL-Dateien auf die aktuelle Platte. Orca bestimmt dann die Position, objektbezogene
   Einstellungen gehen verloren.
7. Der Abschlussbericht zeigt:
   - die Zahl der angepassten Löcher je Form, mit Fallbacks,
   - jedes nicht anpassbare Loch mit Grund.

## Einstellungen (persistent)

| Einstellung | Standard | Bedeutung |
|---|---|---|
| Dachform | Teardrop | bevorzugte Form; bei Platzmangel automatisch Teardrop → gekappt → flach |
| Grenzwinkel | 45° | Überhang ab dem ein Loch kritisch ist (von der Senkrechten gemessen); auch Flankenwinkel des Teardrops |
| Kappungshöhe | 0,5 mm | Höhe des flachen Dachs über dem Lochkreis beim gekappten Teardrop |
| Mindestwand | 0,8 mm | Restwand, die um den neuen Dachkörper stehen bleiben muss |
| Ø min / Ø max | aus | optionaler Durchmesserfilter (gefilterte Löcher erscheinen grau) |

## Wie es arbeitet

- **Erkennung** (`detect.py`):
  - Das Plugin rechnet das Weltmesh aus Instanz- und Volumenmatrix (bei gespiegelten Instanzen
    wird die Dreiecksorientierung umgedreht).
  - Dreiecke, deren Normalen weniger als 50° auseinanderliegen, werden zu Regionen verbunden.
  - Die Achse ist der kleinste Eigenvektor der Normalen-Kovarianz. Das Plugin entfernt iterativ
    Dreiecke, die entlang der Achse zeigen.
  - Zusätzlich liefern die Knickkanten zwischen den Facetten Achskandidaten. So werden auch
    Löcher gefunden, die über eine flache Kante (z. B. 45°-Senkung) mit Nachbarflächen verschmolzen sind.
  - Schließt an ein Lochende eine Senkung oder Fase an (sich aufweitende Fläche, 15–75°), wird
    sie dem Loch zugeordnet. Bericht: „mit Senkung“.
  - Danach folgen ein Kreisfit und die Unterscheidung konkav (Loch) / konvex (Zapfen).
  - Ob ein Loch kritisch ist, ergibt sich aus den echten Facettennormalen.
  - Ob ein Ende offen ist, klärt ein Punkt-in-Körper-Test.
- **Dach** (`roof.py`):
  - Die Dachspitze zeigt in Richtung der Projektion von +Z in die Querschnittsebene. Das gilt
    auch für gedrehte und geneigte Achsen.
  - Der Schnittkörper ist ein Prisma entlang der Achse:
    - bei Durchgangslöchern 1 mm über die Austrittsflächen hinaus,
    - bei Sacklöchern genau bis zum Boden.
  - Abgezogen wird mit `manifold3d`; das Ergebnis ist garantiert manifold.
  - Senkung oder Fase am Lochende: Das Dachprofil läuft als einfacher Extrude gerade durch sie
    hindurch bis zu ihrem Ende. Am Grund der Senkung, wo sie enger ist als das Dach, entsteht
    eine Kerbe; der Rest der Senkung bleibt rund.
  - Im Zylinder sitzt das Dach auf der echten Facettenkontur des Lochs (kein idealer Kreis).
    Geschnitten wird nur die Dachkappe; sie berührt die Lochwand nur an den beiden Kanten,
    an denen das Dach beginnt.
- **Platzprüfung:**
  1. Der Dachbereich (Profil minus Lochkreis) muss vollständig im aktuellen Körper liegen,
     sonst gilt das Loch als „Durchbruch“ (nach außen, in Loch #k oder in das neue Dach eines
     anderen Lochs).
  2. Der um die Mindestwand verbreiterte Dachbereich muss ebenfalls im Körper liegen, sonst gilt
     es als „Wandstärke“.
  - Ausnahme Austritt: Ragt das Dach nur direkt an einem offenen Lochende ins Freie (höchstens
    einen Lochradius weit, z. B. weil die Außenfläche dort abfällt), ist das kein Durchbruch –
    wie bei einem schräg austretenden Loch.
  3. Die Löcher werden nacheinander gegen den jeweiligen Zwischenstand geprüft.
- **Projekt** (`project3mf.py`):
  - Hängt je betroffener Platte eine Kopie-Platte mit allen ihren Objekten an die exportierte 3MF an.
  - Berechnet das Plattenraster wie Orca (Spaltenzahl aus der Plattenanzahl, Abstand =
    Bettgröße × 1,2). Wechselt die Spaltenzahl, verschiebt es vorhandene Platten mit.

## Bekannte Grenzen

- Die Plugin-API von Orca 2.5.2 kann das Modell nicht direkt ändern, keine Auswahl lesen und
  nichts in der 3D-Ansicht hervorheben. Daher gibt es Objekt-Bereich und Checkboxen im Dialog
  und eine Querschnittskizze statt Hervorhebung.
- Nur runde Löcher. Sechskant und Langloch werden nicht erkannt. Löcher mit weniger als 8
  Segmenten werden nicht zuverlässig erkannt.
- Teilweise angeschnittene Löcher (Lochwand < 360°) und unsaubere Kreisfits meldet das Plugin
  als „unsichere Erkennung“ und ändert sie nicht. Deutlich nicht kreisförmige konkave Flächen
  (z. B. große Innenrundungen) gelten nicht als Loch.
- Löcher ohne Decke (Lagerschale, U-Nut, Bohrung durch eine abgeschrägte Kante) erscheinen grau
  als „oben offen – kein Dach nötig“.
- Eine gestufte Bohrung (z. B. Ansenkung Ø24 + Ø20) erscheint als zwei Löcher, je Durchmesser eins.
- Negativvolumen werden nicht berücksichtigt. Löcher, die erst durch ein Negativvolumen entstehen,
  findet das Plugin nicht.
- Bei mehreren Instanzen wird nur Instanz 1 ausgewertet; die korrigierte Geometrie gilt für alle Instanzen auf der Kopie-Platte.
- Bemalung (Support, Naht, Farbe) geht an geänderten Teilen verloren. Objekt-Einstellungen
  bleiben bei Weg B erhalten.
- Die Wandprüfung ist konservativ. Ist die vorhandene Seitenwand neben dem Loch schon dünner als
  die Mindestwand, kann das Loch als „Wandstärke“ abgelehnt werden.
- Das 3MF-Projektformat ist Orca-intern. Nach Orca-Updates kann Weg B scheitern; dann greift
  automatisch Fallback A.
- Die Vorschaubilder einer Kopie-Platte sind anfangs die der Quellplatte. Orca erneuert sie beim Speichern.

## Entwicklung

```bash
uv venv -p 3.12 .venv && uv pip install --python .venv/bin/python numpy manifold3d pytest build setuptools wheel
.venv/bin/python -m pytest
```

- `tests/test_detect.py`, `tests/test_fix.py` testen Erkennung und Geometrie an generierten
  Testkörpern. Geprüft wird unter anderem, dass das Ergebnis wasserdicht ist und sich außerhalb
  der Dachbereiche nicht verändert hat.
- `tests/test_project3mf.py` testet den 3MF-Umbau mit einer von Orca 2.5.2 erzeugten Datei.
  Ist Orca installiert, läuft zusätzlich ein Integrationstest über die Orca-CLI: Er prüft, dass
  Orca das neue Objekt Platte 2 zuordnet.
- `tests/test_plugin_flow.py` testet den kompletten Plugin-Ablauf mit einem Fake-`orca`-Modul.

`reference_plugins/` enthält die Referenz-Plugins aus Phase 0 (BumpMesh, OrcaCAD), `docs/phase0.md`
die API-Recherche.
