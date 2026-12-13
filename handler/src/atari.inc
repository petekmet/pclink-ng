; Atari OS equates used by the PCLink-NG handler.

; Page zero
WARMST  = $08           ; 0 = cold start in progress, $FF = warm
BOOTQ   = $09           ; BOOT?: bit 0 = disk boot done (OS calls DOSINI on RESET)
DOSVEC  = $0A
DOSINI  = $0C
RAMTOP  = $6A

; ZIOCB: CIO copies the caller's IOCB here before calling a handler
ICHIDZ  = $20
ICDNOZ  = $21           ; unit number (the n of Hn:, 1 if none given)
ICCOMZ  = $22           ; command
ICSTAZ  = $23
ICBALZ  = $24           ; buffer address (the file spec for OPEN and XIO)
ICBAHZ  = $25
ICPTLZ  = $26
ICPTHZ  = $27
ICBLLZ  = $28           ; buffer length
ICBLHZ  = $29
ICAX1Z  = $2A
ICAX2Z  = $2B
ICIDNO  = $2E           ; IOCB number * 16
CIOCHR  = $2F

; Page two / three
RUNAD   = $02E0
INITAD  = $02E2
MEMLO   = $02E7
RAMSIZ  = $02E4           ; RAM size in pages; RAMTOP is reset from it
DDEVIC  = $0300
DUNIT   = $0301
DCOMND  = $0302
DSTATS  = $0303
DBUFLO  = $0304
DBUFHI  = $0305
DTIMLO  = $0306
DBYTLO  = $0308
DBYTHI  = $0309
DAUX1   = $030A
DAUX2   = $030B
HATABS  = $031A         ; 3-byte entries: letter, handler table address
IOCB    = $0340
ICHID   = $0340
ICCOM   = $0342
ICSTA   = $0343
ICBAL   = $0344
ICBAH   = $0345
ICBLL   = $0348
ICBLH   = $0349
ICAX1   = $034A
ICAX2   = $034B
ICAX3   = $034C         ; per-IOCB handler bytes (index with IOCB*16)
ICAX4   = $034D
ICAX5   = $034E

BASICF  = $03F8         ; XL/XE: non-zero keeps built-in BASIC off on RESET

; Cartridge area
CARTCS  = $BFFA         ; cartridge start vector
CART    = $BFFC         ; 0 when a cartridge (or built-in BASIC) is mapped

; Hardware
PORTB   = $D301         ; XL/XE: bit 1 = 1 disables built-in BASIC

; ROM vectors
KEYBDV  = $E420         ; K: handler table (+4: GET byte, address-1)
CIOV    = $E456
SIOV    = $E459

; CIO commands
C_OPEN  = $03
C_GETREC = $05
C_GETCHR = $07
C_PUTREC = $09
C_PUTCHR = $0B
C_CLOSE = $0C

; SIO DSTATS direction values
SIO_READ  = $40
SIO_WRITE = $80
SIO_NONE  = $00

EOL     = $9B
