'use strict'

/**
 * Electron Fuses — applied after electron-builder packs the app but before
 * the installer is created. Fuses are one-way binary flags baked into the exe.
 *
 *
 * Test builds (EVA_TEST_BUILD=1, set by build-electron.ps1 -TestBuild): the one
 * difference from a release build is that EnableNodeCliInspectArguments is ON, so
 * Playwright's electron.launch() (which starts the app with --inspect=0) can attach
 * to the installed app, main process included. An app built this way lets any local
 * process attach a debugger, so it must never be released: the build refuses to run
 * in CI with the flag, and after packaging every build's fuses are read back and
 * checked against what was asked for (a release build with the inspector on fails).
 */

const { flipFuses, getCurrentFuseWire, FuseVersion, FuseV1Options } = require('@electron/fuses')
const path = require('path')
const fs   = require('fs')

const FUSE_OFF = 48   // '0' in the fuse wire
const FUSE_ON  = 49   // '1'

module.exports = async function afterPack(context) {
  const { appOutDir, packager } = context
  const platform = packager.platform.nodeName  // 'win32', 'darwin', 'linux'
  const testBuild = process.env.EVA_TEST_BUILD === '1'

  if (testBuild && (process.env.CI || process.env.GITHUB_ACTIONS)) {
    throw new Error('[fuses] EVA_TEST_BUILD=1 is set in CI. A test build (debugger attach enabled) must never be built by CI or released. Unset EVA_TEST_BUILD.')
  }

  let electronBin
  if (platform === 'win32') {
    electronBin = path.join(appOutDir, 'EVA.exe')
  } else if (platform === 'darwin') {
    electronBin = path.join(appOutDir, 'EVA.app', 'Contents', 'MacOS', 'EVA')
  } else {
    electronBin = path.join(appOutDir, 'eva')
  }

  if (!fs.existsSync(electronBin)) {
    console.warn(`[fuses] Binary not found at ${electronBin} — skipping fuses`)
    return
  }

  console.log(`[fuses] Applying Electron Fuses to: ${electronBin}`)

  await flipFuses(electronBin, {
    version: FuseVersion.V1,
    [FuseV1Options.RunAsNode]:                        false, // Block using EVA.exe as a Node interpreter
    [FuseV1Options.EnableNodeCliInspectArguments]:    testBuild, // false = block --inspect (release); true only for a test build
    [FuseV1Options.EnableEmbeddedAsarIntegrityValidation]: true,  // Verify ASAR hash on startup
    [FuseV1Options.OnlyLoadAppFromAsar]:              true,  // Block loading code from outside ASAR
  })

  // Read the flags back from the binary: what is baked in must be what was intended.
  const wire = await getCurrentFuseWire(electronBin)
  const want = {
    RunAsNode:                             FUSE_OFF,
    EnableNodeCliInspectArguments:         testBuild ? FUSE_ON : FUSE_OFF,
    EnableEmbeddedAsarIntegrityValidation: FUSE_ON,
    OnlyLoadAppFromAsar:                   FUSE_ON,
  }
  const wrong = Object.entries(want).filter(([name, state]) => wire[FuseV1Options[name]] !== state).map(([name]) => name)
  if (wrong.length) {
    throw new Error(`[fuses] read-back does not match what was set: ${wrong.join(', ')}`)
  }

  // The appId for main.js: electron-builder removes the `build` section from the packaged package.json, so the
  // app cannot read it there. main.js passes it to app.setAppUserModelId (banners are named by it on Windows).
  const resourcesDir = platform === 'darwin' ? path.join(appOutDir, 'EVA.app', 'Contents', 'Resources') : path.join(appOutDir, 'resources')
  fs.writeFileSync(path.join(resourcesDir, 'app-id.txt'), packager.appInfo.id + '\n')

  if (testBuild) {
    console.warn('[fuses] *** TEST BUILD: EnableNodeCliInspectArguments is ON. Do not release this installer. ***')
    fs.writeFileSync(
      path.join(appOutDir, 'TEST-BUILD.txt'),
      'This is an EVA TEST build. The Electron inspector fuse (EnableNodeCliInspectArguments) is ON so test tools can attach.\n' +
      'It is not a release build and must not be distributed.\n'
    )
  }
  console.log(`[fuses] Fuses applied and verified (inspector ${testBuild ? 'ON - test build' : 'off'}).`)
}
