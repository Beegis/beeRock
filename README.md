# beeRock

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25481132.svg)](https://doi.org/10.5281/zenodo.25481132)

**Recognition of rock outcrops from images in QGIS** – part of [BeeGis](https://beegis.it), a free suite of QGIS plugins for geological field mapping.

beeRock detects rock outcrop areas from orthophotos, drone and satellite/web imagery shown in the map view (excluding vegetation, water and man-made cover) and creates a polygon layer with a data form, lasso tables and SVG export. It helps to plan field work before going out.

## Requirements
- QGIS 3.40 or later (tested on QGIS 3.40 and 3.44 LTR)
- Windows, macOS or Linux; a tablet PC with GPS is recommended in the field

## Installation
1. Download `beeRock-0.5.3.zip` from the [Releases](https://github.com/Beegis/beeRock/releases) page (or from [beegis.it](https://beegis.it)).
2. In QGIS: *Plugins > Manage and Install Plugins > Install from ZIP*, choose the file and press *Install Plugin*.
3. Save the QGIS project (.qgz) before using the plugin: the data are written in folders next to the project file.

More details are in [`beeRock/README.md`](beeRock/README.md) where available.

## The BeeGis plugins
[beeRock](https://github.com/Beegis/beeRock) · [beeDip](https://github.com/Beegis/beeDip) · [beePic](https://github.com/Beegis/beePic) · [beeBook](https://github.com/Beegis/beeBook) · [beeHand](https://github.com/Beegis/beeHand)

## How to cite
If you use beeRock in your work, please cite the software archive on Zenodo and the BeeGis article (in preparation):

> De Donatis, M. (2026). *beeRock* (version 0.5.3) [QGIS plugin]. Zenodo. https://doi.org/10.5281/zenodo.25481133

The DOI https://doi.org/10.5281/zenodo.25481132 always points to the latest version. Citation details are in [`CITATION.cff`](CITATION.cff); on GitHub use *Cite this repository*.

## Bug reports and ideas
Please open an [issue](https://github.com/Beegis/beeRock/issues) or write to info@beegis.it.

## Licence
beeRock is free software released under the GNU General Public License v3.0 or later (see [LICENSE](LICENSE)).

Conceived, developed and tested by Mauro De Donatis (Department of Pure and Applied Sciences (DiSPeA), University of Urbino Carlo Bo, Italy).
