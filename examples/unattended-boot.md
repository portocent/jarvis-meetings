# One server PC: start unattended after a power cut (example)

**Goal:** after a power cut, the GPU machine (`pc`) turns itself on, unlocks
its disk without anyone typing the password, and `jarvis-server` runs again.
This is how the author's PC was set up (Omarchy, Arch Linux, a LUKS disk);
adapt it to yours.

Three things were in the way:

| # | Problem | Fix |
|---|---|---|
| 1 | Only `docker.socket` was enabled. After a reboot the daemon does not start until something uses the socket, so the Jarvis container does not come back even with `restart: unless-stopped`. | Enable `docker.service`. |
| 2 | The PC does not turn on when power returns. | A BIOS option. |
| 3 | The disk (LUKS) asks for its password on every boot. The initramfs uses the classic `encrypt` hook, which cannot use the TPM2. | systemd hooks (`sd-encrypt`) and enrolling the TPM2. |

That PC: Omarchy, the Limine boot loader with a UKI (`systemd-stub`), Secure
Boot **off**, TPM 2.0 at `/dev/tpmrm0`, `tpm2-tss` installed, systemd 262.
The LUKS partition is `/dev/nvme1n1p2` below; use yours. Its hooks were:
`base udev plymouth keyboard autodetect microcode modconf kms keymap consolefont block encrypt filesystems fsck btrfs-overlayfs resume`.

> Do it with physical access (keyboard and screen). If something fails, the
> boot stops at the password screen or an emergency console, and SSH will not
> help.

---

## 0. Before you start

- Have the **current disk password** at hand. It stays as a fallback; no step
  removes it.
- Take a snapshot you can boot from Limine:
  ```bash
  sudo snapper -c root create --description "before TPM2"
  ```
- Have an Arch or Omarchy USB stick at hand, in case the PC does not boot (see
  "Going back").

## 1. Docker at boot (no reboot needed)

```bash
sudo systemctl enable docker.service
systemctl is-enabled docker.service docker.socket    # enabled / enabled
```

Nothing running changes; Docker and the `restart: unless-stopped` containers
now start at boot.

## 2. BIOS: power on when power returns

At the next reboot, enter the BIOS (often `Del` or `F2`) and look for an
option like:

- **Restore on AC Power Loss** → **Power On**. Usually under
  `Advanced → APM Configuration` or `Advanced → Power Management`. Some boards
  call it **AC Back** or **State After G3**.

Leave Secure Boot and the other TPM options alone: step 5 binds the key to
the current firmware state.

## 3. A systemd initramfs (still without the TPM)

First the boot moves to systemd's unlock with the usual password. If that
works, step 5 only adds the TPM.

### 3.1 The LUKS UUID

```bash
sudo cryptsetup luksUUID /dev/nvme1n1p2      # use it as <luks-uuid> in 3.3
```

### 3.2 Hooks: a file of your own, loaded last

Omarchy sets the hooks in `/etc/mkinitcpio.conf.d/omarchy_hooks.conf`, and its
updates may rewrite that file. So it is not edited: a `zz-…` file loads after
it and transforms the list:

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

With the hooks above, the result is exactly:

```
base systemd plymouth keyboard autodetect microcode modconf kms sd-vconsole block sd-encrypt filesystems fsck sd-btrfs-overlayfs
```

### 3.3 Which volume to unlock: `/etc/crypttab.initramfs`

`sd-encrypt` does not read `cryptdevice=`; it reads this file, which is copied
into the initramfs. The kernel line in `/etc/default/limine` is **not
touched**: `cryptdevice=` stays as a fallback in case you go back to the
classic hook.

```bash
echo 'root UUID=<luks-uuid> none tpm2-device=auto' | sudo tee /etc/crypttab.initramfs
```

- `root` → creates `/dev/mapper/root`, the name `root=` and `resume=` use.
- `tpm2-device=auto` → tries the TPM2 and, if it holds no key or the key does
  not fit, asks for the password.

### 3.4 Rebuild the boot images

```bash
sudo limine-mkinitcpio
```

The output must show `-> Running build hook: [sd-encrypt]` and no
`[encrypt]`. On an error, **do not reboot**: delete the two files (see
"Going back") and run `sudo limine-mkinitcpio` again.

### 3.5 Reboot and check

```bash
sudo reboot
```

It must ask for the disk password (now on the systemd/plymouth screen) and
boot as usual. Then:

```bash
lsblk -o NAME,FSTYPE,MOUNTPOINTS /dev/nvme1n1   # root mounted as always
systemctl is-active docker tailscaled sshd         # active ×3
docker ps --format '{{.Names}} {{.Status}}'        # the jarvis-server container: Up …
```

## 4. A recovery key (recommended)

Besides your password, create a long recovery key and keep it in your
password manager, for the day you forget the password or the TPM stops
unlocking.

```bash
sudo systemd-cryptenroll --recovery-key /dev/nvme1n1p2
```

The key is shown only once.

## 5. Enroll the TPM2

```bash
sudo systemd-cryptenroll --tpm2-device=auto --tpm2-pcrs=0+7 /dev/nvme1n1p2
# asks for the current disk password
sudo systemd-cryptenroll /dev/nvme1n1p2       # lists: password, recovery, tpm2
```

**Why PCR 0+7:** the key is released only if the firmware (PCR 0) and the
Secure Boot state (PCR 7) are today's.

- **No need to repeat it** after a kernel or Omarchy update (they change the
  UKI, which is measured in other PCRs).
- **Repeat it** after a BIOS update or a Secure Boot change: the TPM stops
  unlocking, the boot asks for the password, and you enroll again:
  ```bash
  sudo systemd-cryptenroll --wipe-slot=tpm2 --tpm2-device=auto --tpm2-pcrs=0+7 /dev/nvme1n1p2
  ```

**What it protects and what it does not:** with Secure Boot off, the data is
safe if **only the disk** is stolen, because without this TPM it cannot be
decrypted. If **the whole PC** is taken, it boots by itself; the data is
still behind the desktop login, but someone with time could extract the key.
That is the price of booting with nobody in front. To harden it later, turn
on Secure Boot with `sbctl` and enroll again.

## 6. Final test: simulate the cut

1. `sudo reboot`: it must boot **without asking for a password**.
2. Power it off (`sudo poweroff`), **unplug it** for 10 s and plug it back:
   it must turn on (step 2) and unlock (step 5) by itself.
3. From a client:
   ```bash
   curl -s -o /dev/null -w "%{http_code}\n" http://pc:<port>/    # 200 or 401
   .venv/bin/python -m jarvis.remote.client status
   ```

If everything answers, the PC survives a power cut.

## Going back

**If it boots** (with the password):

```bash
sudo rm /etc/mkinitcpio.conf.d/zz-tpm2-systemd.conf /etc/crypttab.initramfs
sudo limine-mkinitcpio                        # back to the "encrypt" hook + cryptdevice=
sudo systemd-cryptenroll --wipe-slot=tpm2 /dev/nvme1n1p2   # if you enrolled the TPM
```

**If it does not boot:**

1. In the Limine menu, pick the "before TPM2" snapshot or the *fallback*
   entry.
2. If that fails too, boot the Arch or Omarchy USB:
   ```bash
   cryptsetup open /dev/nvme1n1p2 root
   mount -o subvol=@ /dev/mapper/root /mnt
   mount /dev/nvme1n1p1 /mnt/boot
   arch-chroot /mnt
   rm /etc/mkinitcpio.conf.d/zz-tpm2-systemd.conf /etc/crypttab.initramfs
   limine-mkinitcpio
   exit; reboot
   ```
