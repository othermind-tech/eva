'use strict'

// Reads the Electron fuses baked into an EVA executable and checks them.
//
//   node build/scripts/check_fuses.js <path to EVA.exe> [release|test]
//
// release (default): the inspector fuse (EnableNodeCliInspectArguments) must be OFF; this is what every shipped
//                    build must have. Exit 1 if it is on.
// test:              the inspector fuse must be ON (a build made with build-electron.ps1 -TestBuild, which
//                    Playwright's electron.launch() needs). Exit 1 if it is off.
// Works on a packaged installer folder (installer/win-unpacked/EVA.exe) and on an installed app
// (for example %LOCALAPPDATA%\Programs\EVA\EVA.exe). Needs @electron/fuses (build/node_modules).

const path = require('path')
const { getCurrentFuseWire, FuseV1Options } = require(require.resolve('@electron/fuses', { paths: [path.join(__dirname, '..')] }))

const FUSE_ON = 49

async function main() {
  const [exe, mode = 'release'] = process.argv.slice(2)
  if (!exe || !['release', 'test'].includes(mode)) {
    console.error('usage: node check_fuses.js <EVA.exe> [release|test]')
    process.exit(2)
  }
  const wire = await getCurrentFuseWire(exe)
  const state = (name) => (wire[FuseV1Options[name]] === FUSE_ON ? 'on' : 'off')
  for (const name of ['RunAsNode', 'EnableNodeCliInspectArguments', 'EnableEmbeddedAsarIntegrityValidation', 'OnlyLoadAppFromAsar']) {
    console.log(`  ${name.padEnd(40)} ${state(name)}`)
  }
  const inspector = state('EnableNodeCliInspectArguments')
  const wantInspector = mode === 'test' ? 'on' : 'off'
  if (inspector !== wantInspector) {
    console.error(`FAIL: inspector fuse is ${inspector}, a ${mode} build needs it ${wantInspector}.`)
    process.exit(1)
  }
  console.log(`OK: ${mode} build (inspector ${inspector}).`)
}

main().catch((e) => { console.error('ERROR:', e.message); process.exit(2) })
