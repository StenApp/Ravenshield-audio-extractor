# XIII (PS2 Prototype) Sound Extractor — Format-Dokumentation

## Übersicht

Der frühe PlayStation-2-Prototyp von **XIII** (Mai 2003, Unreal Engine 2) verwendet eine frühe PS2-Variante von Ubisofts **DARE Audio Engine** in Kombination mit dem **UHX-System** (*Unreal Hybrid Sound*).  
Im Gegensatz zu *RavenShield* (PC) sind Metadaten und Audiodaten auf der PS2 strikt getrennt:

- **UAX** (`..\Sounds\*.uax`) — Kataloge für UHX-GUIDs und DARE-Skript-Events (enthalten selbst **kein Audio**).
- **HX2** (`*.hx2` in `SOUNDS\PS2\`) — Level- und System-Soundbänke mit modifizierten `RIFF`-Headern, `datx`-Zeigern, Lip-Sync-Markern und 4-Byte-Objekt-IDs.
- **DATA.HOS** (`SOUNDS\PS2\DATA.HOS`, ~7 MB) — Zentrales Archiv für kurze Mono-Soundeffekte (Sony SPU2 ADPCM).
- **DATA.HST** (`SOUNDS\PS2\DATA.HST`, ~150 MB) — Zentrales Streaming-Archiv für Dialoge (Mono) und Musik/Ambience (Stereo Interleaved).

---

## UAX-Format (UHX-Katalog)

Standard Unreal Engine 2 Package (`Version 100 / 0x0064`, `Licensee 52 / 0x0034`), enthält aber keine `DareEvent`-Payloads wie in *RavenShield*, sondern UHX-Verweise.

### Package-Header (0x00)
| Offset | Typ   | Beschreibung               |
|--------|-------|----------------------------|
| 0x00   | u32   | Magic: `0x9E2A83C1`        |
| 0x04   | u16   | Package Version (`100`)    |
| 0x06   | u16   | Licensee Version (`52`)    |
| 0x0C   | u32   | Anzahl Namen               |
| 0x10   | u32   | Offset Namen-Tabelle       |
| 0x14   | u32   | Anzahl Exports             |
| 0x18   | u32   | Offset Export-Tabelle      |

### Export-Daten (UHX GUID-Referenz)
Jedes `Sound`-Export-Objekt verweist auf eine 16-stellige Hex-GUID im ASCII-Format (z. B. `4A526130-BF77-FC6A`), die den internen Namen (`Amos01_Amos_00`) identifiziert:
- **Voice-Pakete** (z. B. `Amos01Voices.uax`): Enthalten ausschließlich Dialog-Namen (`Level_Charakter_Index`) und deren GUIDs.
- **Hauptkatalog** (`XIIISound.uax`): Enthält alle globalen Sound-Kategorien (`Guns`, `Footsteps`, `Vehicles`, `Impacts`, `Ambient`, `Movers`, `Switchs`, `Interface`, `Music`) sowie DARE-Skript-Events (`Kategorie__Objekt__hEvent`, z. B. `Plage01__hPlayMusic`).

---

## HX2-Format (PS2 Soundbank)

Die `.hx2`-Dateien (`BAR01.HX2`, `FIX.HX2`, `USA01.HX2` usw.) verknüpfen die DARE-Objekte mit den physischen Byte-Offsets in `DATA.HOS` und `DATA.HST`.

### 1. Audio-Referenzblock (`CPS2WaveFileIdObj`)
Jeder Audio-Stream wird durch ein `CPS2WaveFileIdObj` eingeleitet, direkt gefolgt von einer **4-Byte-Objekt-ID** und einem modifizierten `RIFF`-Header:

| Rel. Offset | Typ   | Beschreibung                                      |
|-------------|-------|---------------------------------------------------|
| +0x00       | str   | Objekt-Typ: `"CPS2WaveFileIdObj"` (17 Bytes)      |
| +0x11       | u32   | **obj_id** (4-Byte Resource-ID, z. B. `0x5CE421D7`)|
| +0x15       | 13 B  | Flags / Padding                                   |
| +0x22       | str   | Archiv-Pfad: `".\Data.hos"` oder `".\Data.hst"`|
| +0x2C       | str   | `"RIFF"` + Chunk-Größe (u32) + `"WAVEfmt "` (12 B)|
| +0x40       | u32   | fmt-Chunk-Größe (`0x10`)                          |
| +0x44       | u16   | Format-Tag (`0x03`)                               |
| +0x46       | u16   | **channels** (`1` = Mono, `2` = Stereo)           |
| +0x48       | u32   | **sample_rate** (z. B. `11025`, `22050`, `44100`) |
| +0x54       | str   | `"datx"` (ersetzt den regulären `"data"`-Chunk)   |
| +0x58       | u32   | datx-Chunk-Größe (`0x08`)                         |
| +0x5C       | u32   | **byte_size** (Länge des ADPCM-Streams in Bytes)  |
| +0x60       | u32   | **data_offset** (Start-Offset in HOS oder HST)    |

### 2. Optionaler Lip-Sync-Block (`cue ` / `LIST`)
Bei Sprachaufnahmen folgt direkt nach `data_offset` ein Standard-RIFF-Cue-Block (`"cue "` + `"LIST"` mit `"adtl"` und `"labl"`-Einträgen wie `"Pause"` / `"Unpause"`). Dieser Block kann **180–250 Bytes** lang sein und steuert die Mundanimationen.

### 3. Namens- und Metadatenblock (`CPS2WavResData`)
Nach dem `datx`- bzw. `LIST`-Chunk folgt das zugehörige Ressourcen-Objekt mit derselben **4-Byte-Objekt-ID**:

| Rel. Offset | Typ   | Beschreibung                                      |
|-------------|-------|---------------------------------------------------|
| +0x00       | str   | Objekt-Typ: `"CPS2WavResData"` (14 Bytes)         |
| +0x0E       | u32   | **obj_id** (identisch mit `CPS2WaveFileIdObj`!)    |
| +0x12       | 8 B   | Flags / Parameter                                 |
| +0x1A       | u32   | **name_len** (Länge des Namensstrings)            |
| +0x1E       | str   | **sound_name** (ASCII, nullterminiert, z. B. `USA01_SPADS1_01`)|

### ID-Pairing-Logik
Da der `cue`/`LIST`-Block dazwischen variabel lang ist, werden beide Blöcke über ihre **4-Byte-`obj_id`** verknüpft:
```
CPS2WaveFileIdObj [obj_id]  <--->  CPS2WavResData [obj_id] → sound_name
```
Streams ohne eigenes `CPS2WavResData` (z. B. adaptive Level-Musik-Loops auf Offset `0x00000000`) werden über ihren Archiv-Offset (`Stream_00000000`) oder UAX-GUID-Matches benannt.

---

## DATA.HOS & DATA.HST (PS2 SPU2 ADPCM)

Beide Dateien enthalten rohe, unverschlüsselte **Sony PS2 SPU2 ADPCM**-Daten ohne eigene Datei-Header.

### Aufbau der 16-Byte-ADPCM-Frames
- Jedes 16-Byte-Paket kodiert **28 PCM-Samples** (Kompressionsrate 3,5:1).
- **Byte 0:** Prädiktor-Filter (oberes Nibble) + Shift-Faktor (unteres Nibble).
- **Byte 1 (Loop/End-Flag):**
  - `0x00` / `0x02`: Regulärer Audio-Block
  - `0x01`: **One-Shot-Ende** (stoppt die SPU2-Stimme am Ende des Sounds)
  - `0x07`: Stille-/Dummy-Abschlussblock (`07 00 77 77 ...`)
- Jeder Mono-Sound beginnt in der Regel mit einer **16-Byte-Nullzeile** (`00 00 ... 00`) und wird am Ende mit Null-Bytes auf Sektorgrenzen aufgefüllt.

### Mono vs. Stereo Interleaving
| Archiv     | Kanäle | Format / Layout                                       |
|------------|--------|-------------------------------------------------------|
| `DATA.HOS` | 1 (Mono) | Kontinuierliche 16-Byte-Frames (`VAGp`-kompatibel)  |
| `DATA.HST` | 1 (Mono) | Kontinuierliche 16-Byte-Frames (Dialoge)             |
| `DATA.HST` | 2 (Stereo)| Verschachtelte Kanäle (L/R) mit fester Interleave-Größe|

#### Automatische Interleave-Erkennung (Stereo)
Bei Stereo-Tracks (`channels == 2`) in `DATA.HST` wechseln sich linker und rechter Kanal in festen Byte-Blöcken ab:
- **Frame-Interleave (`0x10` / 16 Bytes):** Abwechselnd 1 Frame links, 1 Frame rechts (häufig bei kurzen Stereo-Effekten).
- **Block-Interleave (`0x800`, `0x2000`, `0x4000`, `0x8000`):** Große Musik-Streams beginnen auf Kanal L mit einer 16-Byte-Nullzeile (`00...00`) bei `+0x0` und auf Kanal R ebenfalls mit einer 16-Byte-Nullzeile exakt am Interleave-Offset (z. B. bei `+0x4000` oder `+0x8000`).

---

## Dekodierung & Container-Header (vgmstream)

Da `DATA.HOS` und `DATA.HST` keine Header besitzen, erzeugt der Extractor für `vgmstream-cli.exe` on-the-fly passende Container-Header:

### 1. Mono-Tracks → `.vag` (48-Byte `VAGp`-Header, Big-Endian)
| Offset | Typ | Wert / Beschreibung          |
|--------|-----|------------------------------|
| 0x00   | str | `"VAGp"`                     |
| 0x04   | u32 | Version (`3`, Big-Endian)    |
| 0x0C   | u32 | `data_size` (Big-Endian)     |
| 0x10   | u32 | `sample_rate` (Big-Endian)   |
| 0x20   | str | Track-Name (max. 16 Bytes)   |

### 2. Stereo-Tracks → `.ss2` (40-Byte `SShd`/`SSbd`-Header, Little-Endian)
| Offset | Typ | Wert / Beschreibung          |
|--------|-----|------------------------------|
| 0x00   | str | `"SShd"`                     |
| 0x04   | u32 | Header-Größe (`24`)          |
| 0x08   | u32 | Codec (`2` = PS2 ADPCM)      |
| 0x0C   | u32 | `sample_rate`                |
| 0x10   | u32 | `channels` (`2`)             |
| 0x14   | u32 | `interleave` (erkannt)       |
| 0x18   | u32 | Loop Start (`0xFFFFFFFF`)    |
| 0x1C   | u32 | Loop End (`0xFFFFFFFF`)      |
| 0x20   | str | `"SSbd"`                     |
| 0x24   | u32 | `data_size`                  |
