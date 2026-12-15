# Bounded host storage

Each compute account can bind its Agora registries and SSH receiver to one
fixed-capacity host filesystem. The operating system charges console logs,
Git objects, snapshots, databases, per-run boot images, staged uploads and the
runner image cache written there against the same capacity. Each host enforces
its own limit. The existing 48 MiB kept-workspace transfer limit still applies
to a single transfer. Guest RAM budgets are independent.

## Setup

1. Measure all registries and runner directories that will move, including
   installed image seeds and kept workspaces. Allow space for filesystem
   metadata, concurrent active root disks, an incoming image alongside its cache
   entry, and the desired free-space reserve. Verify host backing space as well.
   On WSL check the Windows drive holding the distro's VHDX.
2. Run `agora storage create-image NEW_DIRECTORY --limit-mib SIZE` as the
   account that runs Agora. SIZE is the chosen hard capacity in MiB. The new
   directory must be outside any registry or runner directory being moved.
   The command creates a journaled HFS+ disk image on macOS and preallocates
   an ext4 image on Linux and WSL2. An existing dedicated filesystem of the
   intended capacity can also be bound directly.
3. Mount the image at a stable path. On macOS use
   `hdiutil attach -nobrowse -mountpoint MOUNT NEW_DIRECTORY/agora.dmg`.
   On Asahi Linux and inside WSL use
   `sudo mount -o loop,nodev,nosuid NEW_DIRECTORY/agora.ext4 MOUNT`.
   Give the compute account ownership of the mounted filesystem. Use an empty,
   write-protected underlying mountpoint and arrange the same mount at service
   startup. In WSL, put the image on the Linux filesystem. The Windows VHDX
   can retain previously allocated blocks after files are removed.
4. Stop writers before copying. Preserve permissions and contents, including
   hidden files. Keep registries in separate subdirectories of MOUNT and put
   the entire runner tree in `MOUNT/runner` (including `images` and
   `image-cache`). Preserve the old paths used by Agora, C12 and SSH with
   mount mappings or symlinks. On Linux use a bind mount if the Solo5 tender's
   compiled memory-ledger directory is the runner directory. Solo5 opens that
   directory with O_NOFOLLOW. The coordinator registry can itself be the
   mountpoint to preserve its canonical discovery path. Verify existing registry discovery IDs and saved
   paths before resuming clients. Check for nested mounts and symlinks leading
   outside the volume. Operator-maintained source checkouts, explicit external
   workspaces and independent build or system logs consume space wherever
   they reside. Relocate them separately if they belong to this budget.
5. Install the updated standalone `scripts/compute-hvt` at the receiver path
   actually selected by the coordinator's compute.json on each runner.
   Install `scripts/host-volume` beside a copy named `compute-hvt` for
   administration. As the service account, run
   `agora storage bind MOUNT --limit-mib SIZE --reserve-mib RESERVE` or
   call `scripts/host-volume bind` with the same arguments. A private volume
   identity marker and an external policy at `~/.config/agora/host-volume.json`
   pin the mount. Repeating the same bind is safe.
6. Run `agora storage status` on the coordinator and
   `scripts/host-volume status` on each runner. Start the services using the
   updated launcher, exercise a thread and a market, and verify their files
   and runner staging land on the intended filesystems before retiring the old
   copies. During rollback, stop writers and restore the data paths and policy
   together.

## Admission and recovery

Local managed guest placement checks remaining space against the configured
reserve. The remote receiver also budgets the declared image sizes and missing
cache entries under its staging lock. A runner with insufficient capacity
declines the manifest so placement can try the next runner or wait. The
reserve is an admission threshold. Existing writers can consume it and will
receive a filesystem-full error at the hard limit. A full coordinator can
therefore prevent a remote launch from being staged.

The normal registry launcher verifies the mount before starting the controller
and directs temporary files into the registry. An offline or substituted
volume blocks startup. A receiver with an unavailable volume declines work.
Mount the same volume again to restore access. Preserve the policy outside the
mount across upgrades. Keep operator backups on a separately budgeted volume.

Run `test/host-volume` to mount, fill and detach a fresh 64 MiB image under
a temporary HOME. It exercises aggregate capacity, receiver refusal and the
offline guard without changing the service account's policy.
