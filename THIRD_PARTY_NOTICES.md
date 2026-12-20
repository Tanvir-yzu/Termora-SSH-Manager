
# Third-party notices

Termora SSH Manager uses the third-party components below. Each one is licensed under its own
terms, which are not changed by the Termora license. Check each project's own LICENSE file for the
full text.


| Component                      | Used for                         | License                          |
| -------------------------------- | ---------------------------------- | ---------------------------------- |
| PySide6 / Qt 6 (Qt for Python) | User interface                   | LGPL-3.0 (also GPL / commercial) |
| FFmpeg libraries supplied with Qt | Media playback                | LGPL-2.1-or-later                |
| pyte                           | Terminal emulation               | LGPL-3.0                         |
| wcwidth                        | Character widths in the terminal | MIT                              |
| keyring                        | OS credential store              | MIT                              |
| pyqtgraph                      | Monitoring charts                | MIT                              |
| numpy                          | Data for charts                  | BSD-3-Clause                     |
| pywinpty (Windows)             | ConPTY terminals                 | MIT                              |
| pywin32-ctypes (Windows)       | Windows credential access        | BSD-3-Clause                     |
| ptyprocess (Linux)             | Unix terminals                   | ISC                              |

## LGPL components

PySide6/Qt and pyte are used under the GNU Lesser General Public License v3. Termora uses them as
separate, dynamically loaded Python libraries. You may replace them with your own modified version
of the same library. The LGPL source code for these libraries is available from their projects:

- PySide6 / Qt: https://code.qt.io and https://pypi.org/project/PySide6/
- pyte: https://github.com/selectel/pyte
- FFmpeg: https://ffmpeg.org/download.html

External programs such as OpenSSH, adb and scrcpy are not part of Termora. Termora runs the copies already
installed on your system, or downloaded from their official sources by the Remote Devices setup
script, and they stay under their own licenses.
