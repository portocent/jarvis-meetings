# PC: arranque desatendido tras un corte de luz

**Objetivo:** si se va la luz durante el viaje, `pc` debe encenderse solo, desbloquear el disco sin que nadie escriba la contraseña y dejar `jarvis-server` funcionando.

Hoy fallan tres cosas:

| # | Problema | Arreglo |
|---|---|---|
| 1 | Docker solo tiene activado `docker.socket`. Tras un reinicio, el demonio no arranca hasta que alguien usa el socket, así que el contenedor de Jarvis no vuelve aunque tenga `restart: unless-stopped`. | Activar `docker.service`. |
| 2 | El PC no se enciende solo al volver la corriente. | Opción de la BIOS. |
| 3 | El disco (LUKS en `nvme1n1p2`) pide la contraseña en cada arranque. El initramfs usa el hook clásico `encrypt`, que no sabe usar el TPM2. | Hooks de systemd (`sd-encrypt`) y enrolar el TPM2. |

Datos de este PC (comprobados el 2026-12-04):

- Omarchy, gestor de arranque Limine con UKI (`systemd-stub`), Secure Boot **desactivado**.
- TPM 2.0 en `/dev/tpmrm0`; `tpm2-tss` instalado; systemd 262.
- Partición LUKS: `/dev/nvme1n1p2`, PARTUUID `13919915-d7cc-47b5-bed0-54374bc977b5`, UUID LUKS `4cc7a228-44ac-4ae9-91e1-4dad95c88694` (compruébalo en el paso 3.1).
- Hooks actuales: `base udev plymouth keyboard autodetect microcode modconf kms keymap consolefont block encrypt filesystems fsck btrfs-overlayfs resume`.
- Las claves de Tailscale caducan en mayo-junio de 2027, así que no afectan al viaje.

> Hazlo con acceso físico al PC (teclado y pantalla). Si algo falla, el arranque se queda en la pantalla de contraseña o en una consola de emergencia, y por SSH no podrás arreglarlo.

---

## 0. Antes de empezar

- Ten a mano la **contraseña actual del disco**. Se queda como respaldo; no se borra en ningún paso.
- Haz un snapshot por si quieres volver atrás desde Limine:
  ```bash
  sudo snapper -c root create --description "antes de TPM2"
  ```
- Ten un USB de Arch u Omarchy a mano. Solo hace falta si el PC no arranca (ver "Volver atrás").

## 1. Docker al arranque (sin reiniciar)

```bash
sudo systemctl enable docker.service
systemctl is-enabled docker.service docker.socket    # enabled / enabled
```

No cambia nada de lo que corre ahora; solo hace que Docker y los contenedores con `restart: unless-stopped` se levanten al arrancar.

## 2. BIOS: encender al volver la corriente

En el próximo reinicio, entra en la BIOS (AMI/American Megatrends; normalmente `Supr` o `F2`) y busca una opción parecida a:

- **Restore on AC Power Loss** → **Power On**. Suele estar en `Advanced → APM Configuration` o `Advanced → Power Management`. En algunas placas se llama **AC Back** o **State After G3**.

No toques Secure Boot ni otras opciones del TPM: el paso 5 ata la clave al estado actual del firmware.

## 3. Initramfs con systemd (todavía sin TPM)

Primero el arranque pasa al desbloqueo de systemd con la contraseña de siempre. Si esto funciona, el paso 5 solo añade el TPM.

### 3.1 Comprueba el UUID del LUKS

```bash
sudo cryptsetup luksUUID /dev/nvme1n1p2
# debe dar 4cc7a228-44ac-4ae9-91e1-4dad95c88694; si no, usa el que salga en 3.3
```

### 3.2 Hooks: archivo propio que se carga el último

Omarchy define los hooks en `/etc/mkinitcpio.conf.d/omarchy_hooks.conf`, y sus actualizaciones pueden reescribirlo. Por eso no se edita: se añade un archivo `zz-…` que se carga después y transforma la lista:

```bash
sudo tee /etc/mkinitcpio.conf.d/zz-tpm2-systemd.conf >/dev/null <<'EOF'
# Jarvis: unlock LUKS with TPM2 → systemd initramfs instead of busybox.
# Loaded last (zz-), so it rewrites whatever Omarchy's hook files set.
# Undo: delete this file and /etc/crypttab.initramfs, then: sudo limine-mkinitcpio
_jarvis_h=()
for _jarvis_x in "${HOOKS[@]}"; do
  case $_jarvis_x in
    udev) _jarvis_h+=(systemd) ;;
    keymap) _jarvis_h+=(sd-vconsole) ;;
    consolefont) ;;                              # included in sd-vconsole
    encrypt) _jarvis_h+=(sd-encrypt) ;;
    btrfs-overlayfs) _jarvis_h+=(sd-btrfs-overlayfs) ;;
    resume) ;;                                   # systemd resumes hibernation itself
    *) _jarvis_h+=("$_jarvis_x") ;;
  esac
done
HOOKS=("${_jarvis_h[@]}")
unset _jarvis_h _jarvis_x
EOF
```

Debe dar exactamente esta lista (lo simulé en este PC el 2026-12-04):

```
base systemd plymouth keyboard autodetect microcode modconf kms sd-vconsole block sd-encrypt filesystems fsck sd-btrfs-overlayfs
```

### 3.3 Qué volumen desbloquear: `/etc/crypttab.initramfs`

`sd-encrypt` no lee `cryptdevice=`; lee este archivo, que se copia dentro del initramfs. La línea del kernel de `/etc/default/limine` **no se toca**: `cryptdevice=` se queda como respaldo por si vuelves al hook clásico.

```bash
echo 'root UUID=4cc7a228-44ac-4ae9-91e1-4dad95c88694 none tpm2-device=auto' \
  | sudo tee /etc/crypttab.initramfs
```

- `root` → crea `/dev/mapper/root`, el mismo nombre que usan `root=` y `resume=`.
- `tpm2-device=auto` → prueba el TPM2 y, si no hay clave en el TPM o no encaja, pide la contraseña.

### 3.4 Regenera las imágenes de arranque

```bash
sudo limine-mkinitcpio
```

En la salida debe aparecer `-> Running build hook: [sd-encrypt]` y ningún `[encrypt]`. Si da un error, **no reinicies**: borra los dos archivos (ver "Volver atrás") y vuelve a ejecutar `sudo limine-mkinitcpio`.

### 3.5 Reinicia y comprueba

```bash
sudo reboot
```

Debe pedirte la contraseña del disco (ahora en la pantalla de systemd/plymouth) y arrancar como siempre. Después:

```bash
lsblk -o NAME,FSTYPE,MOUNTPOINTS /dev/nvme1n1   # root montado como siempre
systemctl is-active docker tailscaled sshd         # active ×3
docker ps --format '{{.Names}} {{.Status}}'        # assistant-cs-jarvis-server-1 Up …
```

## 4. Clave de recuperación (recomendado)

Además de tu contraseña, crea una clave de recuperación larga y guárdala en tu gestor de contraseñas. Sirve si algún día olvidas la contraseña o el TPM deja de desbloquear.

```bash
sudo systemd-cryptenroll --recovery-key /dev/nvme1n1p2
```

La clave solo se muestra una vez.

## 5. Enrolar el TPM2

```bash
sudo systemd-cryptenroll --tpm2-device=auto --tpm2-pcrs=0+7 /dev/nvme1n1p2
# pide la contraseña actual del disco
sudo systemd-cryptenroll /dev/nvme1n1p2       # lista: password, recovery, tpm2
```

**Por qué PCR 0+7:** la clave solo se libera si el firmware (PCR 0) y el estado de Secure Boot (PCR 7) son los de hoy.

- **No hace falta repetirlo** tras actualizar el kernel o Omarchy (cambian el UKI, que va en otros PCR).
- **Sí hace falta repetirlo** tras actualizar la BIOS o cambiar Secure Boot: el TPM dejará de desbloquear, el arranque pedirá la contraseña y tendrás que volver a enrolar:
  ```bash
  sudo systemd-cryptenroll --wipe-slot=tpm2 --tpm2-device=auto --tpm2-pcrs=0+7 /dev/nvme1n1p2
  ```

**Qué protege y qué no:** con Secure Boot desactivado, el disco queda protegido si se roban **solo el disco**, porque sin este TPM no se descifra. Si se llevan **el PC entero**, el PC arranca solo; los datos siguen detrás del login de Omarchy, pero alguien con tiempo podría sacar la clave. Es el precio de arrancar sin nadie delante. Para endurecerlo más adelante: activar Secure Boot con `sbctl` y volver a enrolar.

## 6. Prueba final: simular el corte

1. `sudo reboot`: debe arrancar **sin pedir contraseña**.
2. Apágalo (`sudo poweroff`), **desenchúfalo** 10 s y vuelve a enchufarlo: debe encenderse solo (paso 2) y desbloquear solo (paso 5).
3. Desde el Mac:
   ```bash
   curl -s -o /dev/null -w "%{http_code}\n" http://pc:8766/    # 200 o 401
   ~/python/assistant-cs/.venv/bin/python -m jarvis.remote.client status
   ```

Si todo responde, el PC aguanta un corte de luz.

## Volver atrás

**Si arranca** (con contraseña):

```bash
sudo rm /etc/mkinitcpio.conf.d/zz-tpm2-systemd.conf /etc/crypttab.initramfs
sudo limine-mkinitcpio                        # vuelve al hook "encrypt" + cryptdevice=
sudo systemd-cryptenroll --wipe-slot=tpm2 /dev/nvme1n1p2   # si ya enrolaste el TPM
```

**Si no arranca:**

1. En el menú de Limine, elige la entrada del snapshot "antes de TPM2" o la entrada *fallback*.
2. Si tampoco arranca, entra desde el USB de Arch u Omarchy:
   ```bash
   cryptsetup open /dev/nvme1n1p2 root
   mount -o subvol=@ /dev/mapper/root /mnt
   mount /dev/nvme1n1p1 /mnt/boot
   arch-chroot /mnt
   rm /etc/mkinitcpio.conf.d/zz-tpm2-systemd.conf /etc/crypttab.initramfs
   limine-mkinitcpio
   exit; reboot
   ```
