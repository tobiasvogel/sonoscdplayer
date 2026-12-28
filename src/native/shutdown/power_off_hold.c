/* SPDX-License-Identifier: GPL-2.0-only */
/* Last shutdown stage: keeps the "safe to unplug now" screen on power-off.
 *
 * Staged at every start as /run/initramfs/shutdown (see
 * tools/stage_power_off_hold.sh). After the systemd-shutdown hooks have drawn
 * the final screen, systemd-shutdown hands over to this program as PID 1. By
 * then all services have stopped, file systems are unmounted or read-only and
 * synced.
 *
 * On power-off the kernel is NOT asked to power off: shutting down its drivers
 * resets the display and the final screen would vanish at once. Instead the
 * program waits until the power is unplugged and keeps the hardware watchdog
 * fed, which systemd arms for the shutdown. Reboot, halt and kexec are passed
 * to the kernel at once, as systemd-shutdown would have done.
 *
 * This program runs as PID 1: it must never exit. Keep it trivial.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/reboot.h>
#include <linux/watchdog.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define WATCHDOG_FEED_INTERVAL_SECONDS 2

enum final_action { HOLD_UNTIL_UNPLUGGED, KERNEL_RESTART, KERNEL_HALT, KERNEL_KEXEC };

static enum final_action final_action_for_verb(const char *verb) {
    if (strcmp(verb, "poweroff") == 0)
        return HOLD_UNTIL_UNPLUGGED;
    if (strcmp(verb, "halt") == 0)
        return KERNEL_HALT;
    if (strcmp(verb, "kexec") == 0)
        return KERNEL_KEXEC;
    /* reboot and anything unknown: restart, never stay on by mistake. */
    return KERNEL_RESTART;
}

static const char *final_action_name(enum final_action action) {
    switch (action) {
    case HOLD_UNTIL_UNPLUGGED: return "hold-until-unplugged";
    case KERNEL_HALT: return "halt";
    case KERNEL_KEXEC: return "kexec";
    case KERNEL_RESTART: break;
    }
    return "restart";
}

static int open_hardware_watchdog(void) {
    static const char *const watchdog_paths[] = {"/dev/watchdog0", "/dev/watchdog"};
    for (int attempt = 0; attempt < 2; attempt++) {
        for (size_t index = 0; index < sizeof(watchdog_paths) / sizeof(watchdog_paths[0]); index++) {
            int watchdog = open(watchdog_paths[index], O_WRONLY | O_CLOEXEC);
            if (watchdog >= 0)
                return watchdog;
        }
        /* systemd moves /dev into the new root; mount it ourselves otherwise. */
        (void) mkdir("/dev", 0755);
        (void) mount("devtmpfs", "/dev", "devtmpfs", MS_NOSUID, NULL);
    }
    return -1;
}

static void sleep_seconds(unsigned seconds) {
    struct timespec remaining = {seconds, 0};
    while (nanosleep(&remaining, &remaining) != 0 && errno == EINTR) {
    }
}

static void hold_until_unplugged(void) {
    /* The previous root stays attached read-only below /oldroot. */
    (void) mount(NULL, "/oldroot", NULL, MS_REMOUNT | MS_RDONLY, NULL);
    sync();
    int watchdog = open_hardware_watchdog();
    if (watchdog < 0)
        fputs("power-off-hold: no watchdog device; holding without it\n", stderr);
    fputs("power-off-hold: the system is halted; power may be unplugged now\n", stderr);
    for (;;) {
        if (watchdog >= 0)
            (void) ioctl(watchdog, WDIOC_KEEPALIVE, 0);
        sleep_seconds(WATCHDOG_FEED_INTERVAL_SECONDS);
    }
}

static void pass_to_kernel(enum final_action action) {
    sync();
    int command = LINUX_REBOOT_CMD_RESTART;
    if (action == KERNEL_HALT)
        command = LINUX_REBOOT_CMD_HALT;
    else if (action == KERNEL_KEXEC)
        command = LINUX_REBOOT_CMD_KEXEC;
    (void) reboot(command);
    /* kexec without a loaded kernel fails: restart instead. */
    (void) reboot(LINUX_REBOOT_CMD_RESTART);
    /* Still here: wait, the watchdog (not fed) will restart the system. */
    fputs("power-off-hold: kernel refused the final action\n", stderr);
    for (;;)
        sleep_seconds(60);
}

int main(int argc, char **argv) {
    if (argc == 3 && strcmp(argv[2], "--dry-run") == 0) {
        printf("verb=%s action=%s\n", argv[1], final_action_name(final_action_for_verb(argv[1])));
        return 0;
    }
    if (getpid() != 1) {
        fputs("usage: only run by systemd-shutdown as PID 1; test with: <verb> --dry-run\n", stderr);
        return 2;
    }
    enum final_action action = final_action_for_verb(argc >= 2 ? argv[1] : "reboot");
    if (action == HOLD_UNTIL_UNPLUGGED)
        hold_until_unplugged();
    pass_to_kernel(action);
    return 0; /* not reached */
}
