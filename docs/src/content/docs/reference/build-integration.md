---
title: Build Integration
description: Integrate code generation into Make, CMake, npm scripts, setuptools and MSBuild with a structframe.toml file.
---

Integrate code generation into your build system so generated code automatically reflects changes to schema files. The generator caches its output (an unchanged schema, option set and generator are not regenerated), so it is cheap to run on every build.

## Put the options in `structframe.toml`

Keep the schema, languages and output paths in one file next to your schema instead of repeating them in each build script:

```toml
# structframe.toml
schema = "proto/robot.sf"
lang = ["c", "py"]
out = "build/gen"            # build/gen/c, build/gen/py
c-path = "firmware/src/gen"  # override one language
equality = true
```

Relative paths are resolved against the file's directory. Run `struct-frame` in that directory, or `struct-frame --config path/to/structframe.toml` from anywhere. Every option and the file format are listed in the [CLI Reference](/reference/cli-reference/#config-file-structframetoml).

The generator exits non-zero on schema errors, so every integration below fails the build when the schema is wrong.

## Make (C/C++)

```makefile
SCHEMAS := $(wildcard proto/*.sf)

# One run generates every package imported by robot.sf; the stamp is the
# generation hash file, which is rewritten on every real regeneration.
firmware/src/gen/.structframe.hash: $(SCHEMAS) structframe.toml
	struct-frame --quiet

all: firmware/src/gen/.structframe.hash
```

## CMake (C/C++)

```cmake
find_package(Python3 REQUIRED COMPONENTS Interpreter)

set(SF_OUT ${CMAKE_BINARY_DIR}/gen)
file(GLOB SF_SCHEMAS ${CMAKE_SOURCE_DIR}/proto/*.sf)

add_custom_command(
    OUTPUT ${SF_OUT}/c/.structframe.hash
    COMMAND ${Python3_EXECUTABLE} -m struct_frame ${CMAKE_SOURCE_DIR}/proto/robot.sf
            --lang c --out ${SF_OUT} --quiet
    DEPENDS ${SF_SCHEMAS}
)
add_custom_target(generate_structs DEPENDS ${SF_OUT}/c/.structframe.hash)

add_executable(app main.c)
add_dependencies(app generate_structs)
target_include_directories(app PRIVATE ${SF_OUT}/c)
```

The generation hash file is rewritten on every regeneration, which makes it the `OUTPUT`. The headers are not: a header whose content did not change keeps its timestamp (see [Unchanged files](/reference/cli-reference/#unchanged-files)), so a schema edit only recompiles the sources that include what changed.

## Rebuilding less (C/C++)

Every enum, struct and message has its own header, `<package>/<Type>.h` (`.hpp` for C++), which includes only the headers of the types it uses. `<package>.structframe.h` and `structframe_all.h` include all of them, which is convenient but makes every source file that includes them depend on the whole schema. Include just the types a file uses to keep rebuilds small:

```c
#include "example/Status.h"   /* not example.structframe.h */

ExampleStatus status = {.id = 1, .value = 2.5f};
```

Package-wide declarations (the package ID, constants, `WIRE_HASH` and `<package>_get_message_info`) are only in the package header.

## npm scripts (TypeScript)

Add to `package.json`:

```json
{
  "scripts": {
    "generate": "struct-frame proto/messages.sf --lang ts --ts-path src/generated/ --quiet",
    "build": "npm run generate && tsc",
    "watch": "tsc --watch"
  }
}
```

The output folder has an `index.ts` that exports the runtime and one namespace per package: `import { messages, BufferWriter } from './generated'`.

## Python setuptools

Add to `setup.py`:

```python
import subprocess
import sys

from setuptools import setup
from setuptools.command.build_py import build_py


class BuildWithGenerate(build_py):
    def run(self):
        subprocess.run([sys.executable, '-m', 'struct_frame', 'proto/messages.sf',
                        '--lang', 'py', '--py-path', 'src/generated/', '--quiet'],
                       check=True)  # fail the build on schema errors
        super().run()


setup(
    cmdclass={'build_py': BuildWithGenerate},
    # ...
)
```

From Python code you can also call the generator directly: `from struct_frame import main; main([...])` returns the exit status.

## .NET (C#)

Add to `.csproj` file:

```xml
<Target Name="GenerateStructFrame" BeforeTargets="BeforeBuild">
  <Exec Command="struct-frame proto/messages.sf --lang csharp --csharp-path $(ProjectDir)Generated/ --quiet" />
</Target>
```

`Exec` fails the build when the command exits non-zero.
