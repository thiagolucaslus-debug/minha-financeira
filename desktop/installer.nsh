; Minha Financeira — Smart NSIS Installer
; - Permite escolher qualquer disco/pasta (C:\, D:\, E:\, etc.) em qualquer PC Windows 10/11.
; - Se o disco D:\ existir e nenhuma pasta anterior estiver gravada, sugere D:\Minha Financeira App por padrao.
; - Encerra instancias anteriores automaticamente antes de instalar ou atualizar.
; - Blindagem anti-perda: preserva 100% de $INSTDIR\dados (minha_financeira.db, uploads, backups_locais e sessao) em upgrades e desinstalacoes.

!macro customInstallMode
  StrCpy $isForceCurrentInstall "1"
!macroend

!macro customInit
  ; Envia fechamento gracioso primeiro (permite ao Electron rodar /api/cloud/local-flush + WAL TRUNCATE) antes do kill forcado
  nsExec::ExecToLog 'taskkill /IM "${APP_EXECUTABLE_FILENAME}"'
  Sleep 850
  nsExec::ExecToLog 'taskkill /F /IM "${APP_EXECUTABLE_FILENAME}" /T'
  ${StdUtils.GetParameter} $R9 "D" ""
  ${If} $R9 == ""
  ${AndIf} $perUserInstallationFolder == ""
  ${AndIf} ${FileExists} "D:\*.*"
    StrCpy $INSTDIR "D:\Minha Financeira App"
  ${EndIf}
  ; Backup de seguranca leve e nao-destrutivo dos dados criticos (sem copiar Cache pesado do Chromium)
  StrCpy $R8 "$INSTDIR\..\.__mf_dados_upgrade_guard"
  ${If} ${FileExists} "$INSTDIR\dados\minha_financeira.db"
    RMDir /r "$R8"
    CreateDirectory "$R8"
    CopyFiles /SILENT "$INSTDIR\dados\minha_financeira.db*" "$R8"
    ${If} ${FileExists} "$INSTDIR\dados\.jwt_secret"
      CopyFiles /SILENT "$INSTDIR\dados\.jwt_secret" "$R8"
    ${EndIf}
    ${If} ${FileExists} "$INSTDIR\dados\.cloud_vault_meta.json"
      CopyFiles /SILENT "$INSTDIR\dados\.cloud_vault_meta.json" "$R8"
    ${EndIf}
    ${If} ${FileExists} "$INSTDIR\dados\cloud_vault.json"
      CopyFiles /SILENT "$INSTDIR\dados\cloud_vault.json" "$R8"
    ${EndIf}
    ${If} ${FileExists} "$INSTDIR\dados\uploads\*.*"
      CreateDirectory "$R8\uploads"
      CopyFiles /SILENT "$INSTDIR\dados\uploads\*.*" "$R8\uploads"
    ${EndIf}
    ${If} ${FileExists} "$INSTDIR\dados\backups_locais\*.*"
      CreateDirectory "$R8\backups_locais"
      CopyFiles /SILENT "$INSTDIR\dados\backups_locais\*.*" "$R8\backups_locais"
    ${EndIf}
    ${If} ${FileExists} "$INSTDIR\dados\backups_exportados\*.*"
      CreateDirectory "$R8\backups_exportados"
      CopyFiles /SILENT "$INSTDIR\dados\backups_exportados\*.*" "$R8\backups_exportados"
    ${EndIf}
  ${EndIf}
!macroend

!macro customInstall
  ; Remove copia redundante do updater em LOCALAPPDATA para preservar espaco no disco C:
  RMDir /r "$LOCALAPPDATA\minha-financeira-desktop-updater"
  ${If} $R8 != ""
  ${AndIf} ${FileExists} "$R8\minha_financeira.db"
    ${IfNot} ${FileExists} "$INSTDIR\dados\minha_financeira.db"
      CreateDirectory "$INSTDIR\dados"
      CopyFiles /SILENT "$R8\*.*" "$INSTDIR\dados"
    ${EndIf}
    RMDir /r "$R8"
  ${EndIf}
!macroend

!macro customRemoveFiles
  RMDir /r "$INSTDIR\locales"
  RMDir /r "$INSTDIR\resources"
  Delete "$INSTDIR\*.exe"
  Delete "$INSTDIR\*.dll"
  Delete "$INSTDIR\*.pak"
  Delete "$INSTDIR\*.dat"
  Delete "$INSTDIR\*.bin"
  Delete "$INSTDIR\*.json"
  Delete "$INSTDIR\*.txt"
  Delete "$INSTDIR\*.html"
  Delete "$INSTDIR\*.ico"
  ${IfNot} ${isUpdated}
    RMDir "$INSTDIR"
  ${EndIf}
!macroend
