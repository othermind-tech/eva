; custom.nsh — EVA NSIS customisation
;
; 1. customHeader    → overrides branding text on every installer/uninstaller page
; 2. customUnWelcomePage → adds an uninstaller page with two checkboxes (default: ticked):
;                       delete EVA data / delete saved API keys; customUnInit sets the
;                       silent default (keep both)
; 3. customWelcomePage → the installer's privacy and terms page (assets/license.txt), shown once
; 4. customUnInstall → deletes the user's data folders (%USERPROFILE%\.eva and the older %APPDATA%\EVA) and / or EVA's Credential Manager
;                       entries (<NAME>@eva), each only if its box was ticked
;
; The uninstaller variables are declared /GLOBAL inside customUnWelcomePage
; (uninstaller pass only) so they don't appear unused in the installer and trigger
; NSIS warnings.
;
; Per-user vs machine-wide installs: with "Install for anyone using this computer"
; the installer runs in "all users" shell context, where $APPDATA is
; C:\ProgramData. Electron keeps user data in the per-user %APPDATA%\EVA, so every
; macro below that touches user data switches to the current user's context first
; (EVA_UserContext / EVA_RestoreContext), the same thing electron-builder does for
; its own app-data removal. For a per-user install both macros do nothing.

; Name of the user-data folder under %APPDATA% (Electron's userData = productName).
; A define so a test build can aim at a dummy folder (makensis /DEVA_DATA_SUBDIR=EVAtest).
!ifndef EVA_DATA_SUBDIR
  !define EVA_DATA_SUBDIR "EVA"
!endif

; Name of EVA's current data folder under the user's profile (%USERPROFILE%\.eva). main.js keeps the data
; there for every build; the older %APPDATA%\EVA folder (EVA_DATA_SUBDIR) is Electron's own folder and, for an
; upgraded user, a copy of what the backend moved across (the old folder is never changed by that copy).
; A define so a test build can aim at a dummy folder (makensis /DEVA_NEW_DATA_SUBDIR=.evatest).
!ifndef EVA_NEW_DATA_SUBDIR
  !define EVA_NEW_DATA_SUBDIR ".eva"
!endif

!macro EVA_UserContext
  ${If} $installMode == "all"
    SetShellVarContext current
  ${EndIf}
!macroend

!macro EVA_RestoreContext
  ${If} $installMode == "all"
    SetShellVarContext all
  ${EndIf}
!macroend

; ── Install marker ───────────────────────────────────────────────────────────
; Runs inside the installer's main Section on every install (fresh, reinstall,
; and silent auto-upgrade). Writes a small file to %APPDATA%\EVA\ so that
; main.js can detect the install on the next app launch and trigger the correct
; screen: Welcome (no existing user data) or What's New (returning user).
!macro customInstall
  !insertmacro EVA_UserContext
  CreateDirectory "$APPDATA\${EVA_DATA_SUBDIR}"
  FileOpen $0 "$APPDATA\${EVA_DATA_SUBDIR}\fresh-install" w
  FileWrite $0 "${VERSION}"
  FileClose $0
  ; Clear Chromium disk cache so updated static assets (CHANGELOG.md, etc.)
  ; are always fetched fresh after install. Cache lives in %APPDATA%\EVA\Cache\
  ; and persists across updates because user data is preserved. Without this,
  ; files served with the old max-age header stay cached for up to one year.
  ; Chromium recreates the directory automatically on next launch.
  RMDir /r "$APPDATA\${EVA_DATA_SUBDIR}\Cache"
  !insertmacro EVA_RestoreContext
!macroend

; ── Branding text override ────────────────────────────────────────────────────
; common.nsh sets: BrandingText "${PRODUCT_NAME} ${VERSION}"  (= "EVA 0.1.0")
; This macro is inserted after common.nsh so the last BrandingText wins.
!macro customHeader
  BrandingText "EVA ${VERSION}"
!macroend

; ── Installer: privacy and terms page, shown once ────────────────────────────
; The page is inserted here (customWelcomePage comes before the install-mode page) instead of with nsis.license, so that
; its pre-function can be set. Choosing "all users" makes the installer start itself again elevated (the "inner instance"):
; the options page already skips itself there, and so must this page, or the user would accept the terms twice.
; A person who starts the installer elevated has no outer copy and still sees it once. Updates (silent) skip it as well.
!macro customWelcomePage
  Function EVA_LicensePagePre
    ${If} ${UAC_IsInnerInstance}
    ${AndIf} ${UAC_IsAdmin}
      Abort
    ${EndIf}
    ${If} ${isUpdated}
      Abort
    ${EndIf}
  FunctionEnd
  !define MUI_PAGE_CUSTOMFUNCTION_PRE EVA_LicensePagePre
  !insertmacro MUI_PAGE_LICENSE "${PROJECT_DIR}\assets\license.txt"
!macroend

; ── Installer: one copy per machine ──────────────────────────────────────────
; If an all-users copy is already installed, the choice page is skipped and that copy is upgraded (the template then asks for
; admin rights once). This stops an "only for me" copy from being installed next to an all-users one; the opposite direction
; is already handled by the template (picking all users removes the per-user copy). An explicit /currentuser still wins (it
; clears $hasPerMachineInstallation before this runs), which leaves two copies; uninstall one of them. Not for the uninstaller, which uses the same page function.
!macro customInstallMode
  !ifndef BUILD_UNINSTALLER
    ${If} $hasPerMachineInstallation == "1"
      StrCpy $isForceMachineInstall "1"
    ${EndIf}
  !endif
!macroend

; ── Uninstaller: "delete my data" page ───────────────────────────────────────
; A real checkbox page, shown after the Welcome page of an interactive uninstall.
; (nsDialogs cannot draw from un.onInit, which runs before any wizard page exists, so
; the old checkbox in customUnInit never appeared; the user only saw a Yes/No box.)
; Two independent choices, both ticked by default:
;   EVA_DelData  the user-data folder (conversations, settings; not the workspace)
;   EVA_DelKeys  EVA's saved API keys / MCP keys / sign-in key in Windows Credential Manager
; so a user can, for example, wipe the data but keep the keys for a later reinstall.
; customUnWelcomePage is electron-builder's hook for the uninstaller's first page; it
; replaces the default Welcome page, so MUI_UNPAGE_WELCOME is inserted here as well.
; The variables are declared here, before un.onInit uses them, and only in the
; uninstaller pass (this macro is not expanded in the installer pass).
; Silent uninstalls (the new installer upgrading over an old one) show no pages, so
; both variables keep the "0" (keep) that customUnInit sets.
!macro customUnWelcomePage
  Var /GLOBAL EVA_DelData
  Var /GLOBAL EVA_DelKeys
  Var /GLOBAL EVA_CheckData
  Var /GLOBAL EVA_CheckKeys

  !insertmacro MUI_UNPAGE_WELCOME

  Function un.EVA_DataPage
    !insertmacro MUI_HEADER_TEXT "Uninstall EVA - clean up user data" "Choose what to remove along with EVA."
    !insertmacro EVA_UserContext     ; $APPDATA in the text below = the user's real folder
    nsDialogs::Create 1018
    Pop $0
    ${If} $0 == error
      !insertmacro EVA_RestoreContext
      Abort                          ; no page; both stay "0" = keep
    ${EndIf}

    ${NSD_CreateCheckbox} 0 0 100% 12u "Delete EVA data  (conversations, settings)"
    Pop $EVA_CheckData
    ${NSD_SetState} $EVA_CheckData ${BST_CHECKED}

    ${NSD_CreateLabel} 18u 14u 82% 30u \
      "Removes $PROFILE\${EVA_NEW_DATA_SUBDIR} and the older $APPDATA\${EVA_DATA_SUBDIR}. Your workspace folder, including the vector database, is kept. Uncheck to keep your data."
    Pop $0

    ${NSD_CreateCheckbox} 0 52u 100% 12u "Delete saved API keys and credentials  (provider keys, MCP keys, sign-in key)"
    Pop $EVA_CheckKeys
    ${NSD_SetState} $EVA_CheckKeys ${BST_CHECKED}

    ${NSD_CreateLabel} 18u 66u 82% 30u \
      "Removes EVA's entries from Windows Credential Manager. Uncheck to keep them in Windows Credential Manager."
    Pop $0

    !insertmacro EVA_RestoreContext
    nsDialogs::Show
  FunctionEnd

  Function un.EVA_DataPageLeave
    ${NSD_GetState} $EVA_CheckData $0
    ${If} $0 == ${BST_CHECKED}
      StrCpy $EVA_DelData "1"
    ${Else}
      StrCpy $EVA_DelData "0"
    ${EndIf}
    ${NSD_GetState} $EVA_CheckKeys $0
    ${If} $0 == ${BST_CHECKED}
      StrCpy $EVA_DelKeys "1"
    ${Else}
      StrCpy $EVA_DelKeys "0"
    ${EndIf}
  FunctionEnd

  UninstPage custom un.EVA_DataPage un.EVA_DataPageLeave
!macroend

!macro customUnInit
  StrCpy $EVA_DelData "0"            ; default = keep (silent upgrades never show the page)
  StrCpy $EVA_DelKeys "0"
!macroend

; ── Saved credentials (Windows Credential Manager) ──────────────────────────
; The backend keeps the signing key and every provider / MCP key under the keyring
; service "eva". Windows lists them as "<NAME>@eva" (plus possibly a bare "eva"),
; and the set is open-ended, so enumerate with cmdkey instead of using a fixed list.
; Only runs when the user ticked "Delete saved API keys"; silent upgrades never reach it.
; The service name is a define so a test build can aim at dummy entries
; (makensis /DEVA_CRED_SERVICE=evatest) without touching real ones.
; The match uses "LegacyGeneric:target=", which cmdkey prints in every Windows language.
!ifndef EVA_CRED_SERVICE
  !define EVA_CRED_SERVICE "eva"
!endif

!macro EVA_RemoveCredentials
  nsExec::Exec 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "cmdkey /list | ForEach-Object { if ($$_ -match $\'LegacyGeneric:target=(.+)$$$\') { $$t = $$Matches[1].Trim(); if ($$t -eq $\'${EVA_CRED_SERVICE}$\' -or $$t.EndsWith($\'@${EVA_CRED_SERVICE}$\')) { cmdkey /delete:$$t | Out-Null } } }"'
  Pop $0   ; exit code ignored: a failure here must never block the uninstall
!macroend

!macro customUnInstall
  ; Start-with-Windows item: an uninstalled EVA must not start at sign-in. Skipped when the uninstaller runs
  ; for an update (the new version keeps the user's setting). Electron names the Run value by the app user model id,
  ; which main.js sets to the appId (APP_ID here). Per-user key: it is the uninstalling user's own item.
  ${IfNot} ${isUpdated}
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "${APP_ID}"
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run" "${APP_ID}"
  ${EndIf}
  !insertmacro EVA_UserContext
  ; EVA's first notification makes Electron create its own Start menu shortcut for the current user. The template removes
  ; only the shortcut the installer made, which for an all-users install is in ProgramData, so this one was left behind,
  ; pointing at nothing. Kept on updates. Also kept while this user still has an "only for me" copy (/currentuser can make
  ; a second one): the shortcut of that name is then that copy's. Other Windows users' shortcuts are out of reach.
  ${IfNot} ${isUpdated}
  ${AndIf} $installMode == "all"
    ReadRegStr $0 HKCU "${INSTALL_REGISTRY_KEY}" InstallLocation
    ${If} $0 == ""
      Delete "$SMPROGRAMS\${PRODUCT_NAME}.lnk"
    ${EndIf}
  ${EndIf}
  ${If} $EVA_DelData == "1"
    RMDir /r "$APPDATA\${EVA_DATA_SUBDIR}"
    ${If} $PROFILE != ""                       ; never let an empty profile path turn this into a root-folder delete
      RMDir /r "$PROFILE\${EVA_NEW_DATA_SUBDIR}"
    ${EndIf}
  ${EndIf}
  ${If} $EVA_DelKeys == "1"
    !insertmacro EVA_RemoveCredentials
  ${EndIf}
  !insertmacro EVA_RestoreContext
!macroend
