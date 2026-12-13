/*
 * PhoneSimul PJSIP build tuning: copied to pjlib/include/pj/config_site.h by
 * scripts/build_pjsip.sh / build_pjsip.ps1 and the Dockerfile.
 *
 * The stock PJSIP limits (32 calls, 64 sockets per ioqueue on Windows/select) are far
 * too low for load testing. Every call needs ~2-4 sockets (RTP + RTCP, ICE adds more).
 */
#ifndef PHONESIMUL_CONFIG_SITE_H
#define PHONESIMUL_CONFIG_SITE_H

/* Concurrent calls and accounts */
#define PJSUA_MAX_CALLS              1024
#define PJSUA_MAX_ACC                64
#define PJSUA_MAX_PLAYERS            1100
#define PJSUA_MAX_RECORDERS          1100
#define PJSUA_MAX_CONF_PORTS         (PJSUA_MAX_CALLS + PJSUA_MAX_PLAYERS + PJSUA_MAX_RECORDERS + 16)

/* SIP transactions and dialogs (several transactions per call at high cps) */
#define PJSIP_MAX_TSX_COUNT          (16 * 1024 - 1)
#define PJSIP_MAX_DIALOG_COUNT       (16 * 1024 - 1)

/* Sockets: RTP/RTCP per call + SIP transports.
 * The select() ioqueue cannot exceed FD_SETSIZE: settable on Windows, fixed at 1024 by glibc
 * (and macOS). Linux builds use --enable-epoll and define PHONESIMUL_EPOLL (build_pjsip.sh,
 * Dockerfile); epoll has no such limit. */
#if defined(_WIN32) || defined(_WIN64)
    /* must be set before winsock2.h */
#   ifndef FD_SETSIZE
#       define FD_SETSIZE            4096
#   endif
#   define PJ_IOQUEUE_MAX_HANDLES    4096
#elif defined(PHONESIMUL_EPOLL)
#   define PJ_IOQUEUE_MAX_HANDLES    4096
#else
#   define PJ_IOQUEUE_MAX_HANDLES    1024   /* select(): ~500 concurrent calls */
#endif

/* Logging: allow PhoneSimul's SIP trace (level 4) and debug (5) */
#define PJ_LOG_MAX_LEVEL             5

/* Media: keep memory bounded per call */
#define PJMEDIA_SOUND_BUFFER_COUNT   16
#define PJMEDIA_HAS_VIDEO            0

#endif /* PHONESIMUL_CONFIG_SITE_H */
