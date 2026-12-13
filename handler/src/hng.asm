; PCLink-NG resident CIO handler (H:) for Atari 8-bit computers.
;
; Forwards CIO OPEN/CLOSE/GET/PUT/STATUS/SPECIAL over SIO to the pclink-ng
; server, which does the filesystem work (long names, paths). The protocol and
; memory map are described in ../../docs/DESIGN.md.
;
; Build (MADS):
;   mads hng.asm -o:hng.boot              boot image (default, loads at $0700)
;   mads hng.asm -d:XEX=1 -o:hng.xex      XEX for DOS-less loaders
;   mads hng.asm -d:AUTORUN=1 -o:AUTORUN.SYS
;                                         for DOS 2.x: runs at the top of RAM
;                                         ($9A00 with BASIC), below RAMTOP
; Options: -d:CODE_ORG=$xxxx -d:DEVID=$xx -d:DEVLETTER=nn -d:BUFSIZE=nn
;
; STATUS: tested on real hardware (Atari BASIC over SIO2PC-USB).
; XIO 40 (binary load) and the DOSVEC menu stub are new and not yet tested.

        icl 'atari.inc'

; AUTORUN build: an XEX that DOS loads at LOAD_ORG; its INIT lowers RAMTOP,
; reopens E: so the screen moves down, and copies the handler up to CODE_ORG.
; The top of RAM is used because DOS 2.x's DUP overwrites memory just above
; DOS (where MEMLO points), so a handler there would not survive "DOS".
        .ifdef AUTORUN
XEX = 1
        .ifndef CODE_ORG
CODE_ORG = $9A00
        .endif
        .ifndef LOAD_ORG
LOAD_ORG = $3000
        .endif
TOP_LIMIT = $A000       ; end of the handler's RAM must fit below this
        .else
TOP_LIMIT = $0E00
        .endif

        .ifndef CODE_ORG
CODE_ORG = $0700
        .endif
        .ifndef DEVID
DEVID   = $6E           ; SIO bus id; must match the server's --device-id
        .endif
        .ifndef DEVLETTER
DEVLETTER = 'H'
        .endif
        .ifndef BUFSIZE
BUFSIZE = 128           ; GET/PUT buffer, 1..254
        .endif

PROTO   = 1             ; protocol version sent in HELLO
TIMEOUT = 3             ; DTIMLO (~1.07 s units): a lost frame costs ~4 s, not ~13 s

; XIO codes handled in the handler itself
XIO_STATUS = $0D
XIO_POINT  = $25
XIO_NOTE   = $26
XIO_LENGTH = $27
XIO_GETCWD = $30
XIO_DFREE  = $31
XIO_BLOAD  = $28

ERR_NOTBIN  = 180       ; XIO 40: not an XEX ($FFFF header, end < start)
ERR_OVERLAP = 181       ; XIO 40: a segment would overwrite the handler

        .ifdef XEX
        opt h+
        .else
        opt h-
        .endif

        .ifdef AUTORUN
        org CODE_ORG, LOAD_ORG
        .else
        org CODE_ORG
        .endif

;=============================================================== boot record
        .ifndef XEX
boot_hdr
        .byte 0                                 ; flags
        .byte [end_image-boot_hdr+127]/128      ; sectors to load
        .word boot_hdr                          ; load address
        .word install                           ; DOSINI: called on every RESET
        clc                                     ; boot continuation (load+6)
        rts
        .endif

;=============================================================== handler table
htab    .word h_open-1, h_close-1, h_get-1, h_put-1, h_status-1, h_special-1
        jmp install
        .byte 0

;=============================================================== install
; Runs at boot and on every RESET (through DOSINI): hook HATABS, raise MEMLO,
; reset state, say HELLO so the server closes any channels left open.
install
        ldx #0
in_scan lda HATABS,x
        beq in_add              ; free slot
        cmp #DEVLETTER
        beq in_add              ; replace an existing H:
        inx
        inx
        inx
        cpx #36
        bcc in_scan
        rts                     ; HATABS full: give up quietly
in_add  lda #DEVLETTER
        sta HATABS,x
        lda #<htab
        sta HATABS+1,x
        lda #>htab
        sta HATABS+2,x

        .ifndef XEX
        lda #<dos_entry         ; DOS (BASIC) or a boot without cartridge: menu
        sta DOSVEC
        lda #>dos_entry
        sta DOSVEC+1
        lda #0
        sta dos_ran
        .endif

        .ifndef AUTORUN         ; AUTORUN lives above MEMTOP: MEMLO stays DOS's
        lda #<end_resident
        sta MEMLO
        lda #>end_resident
        sta MEMLO+1
        .endif

        lda #$FF
        sta owner
        lda #0
        sta tog
        sta bcnt
        sta bidx
        ldx #7
in_clr  sta chmode,x
        dex
        bpl in_clr

        jsr hello               ; no server is fine: H: then reports timeouts
        clc
        rts

hello   lda #0
        ldx #8
        jsr setio
        lda #0
        sta DAUX2
        lda #PROTO
        sta DAUX1
        lda #'I'
        ldy #SIO_READ
        jmp sio_go

;=============================================================== OPEN
; Frame: [ICAX1, ICAX2, spec...]
h_open  jsr enter
        jsr release
        bmi ho_rts
        lda ICAX1Z
        sta buf
        lda ICAX2Z
        sta buf+1
        ldx #2
        jsr copy_spec
        lda #0
        jsr setio
        ldx curi
        lda ICDNOZ
        jsr chaux
        lda #'O'
        ldy #SIO_WRITE
        jsr sio_cmd
        bmi ho_rts
        ldx curi
        lda ICAX1Z
        sta chmode,x
        lda ICDNOZ
        sta chunit,x
        ldy #1
ho_rts  rts

;=============================================================== CLOSE
h_close jsr enter
        ldy #1
        lda owner
        cmp curi
        bne hc_send
        lda bdir
        beq hc_drop             ; read buffer: just drop it
        jsr flush
hc_drop lda #$FF
        sta owner
hc_send sty tmp2                ; flush result (1 if nothing to flush)
        lda #0
        tax
        jsr setio
        ldx curi
        lda chunit,x
        jsr chaux
        lda #'C'
        ldy #SIO_NONE
        jsr sio_cmd
        ldx curi
        lda #0
        sta chmode,x
        cpy #0
        bmi hc_rts              ; CLOSE failed: report that
        ldy tmp2                ; otherwise the flush result
hc_rts  cpy #0
        rts

;=============================================================== GET
h_get   jsr enter
        lda owner
        cmp curi
        bne hg_fill
        lda bdir
        bne hg_fill
        ldx bidx
        cpx bcnt
        bcs hg_fill
        lda buf+2,x
        inc bidx
        ldy #1
        rts
hg_fill jsr release
        bmi hg_rts
        lda #0
        ldx #BUFSIZE+2
        jsr setio
        lda #BUFSIZE
        sta DAUX2
        ldx curi
        lda chunit,x
        jsr chaux
        lda #'R'
        ldy #SIO_READ
        jsr sio_go
        bmi hg_rts
        lda buf+1               ; count
        beq hg_none
        sta bcnt
        lda #1
        sta bidx
        lda curi
        sta owner
        lda #0
        sta bdir
        lda buf+2
        ldy #1
        rts
hg_none ldy buf                 ; result: EOF or an error
        bmi hg_rts
        ldy #136                ; no data with a success code: EOF
hg_rts  rts

;=============================================================== PUT
h_put   sta pbyte
        jsr enter
        lda owner
        cmp curi
        bne hp_new
        lda bdir
        beq hp_new
hp_add  ldx bcnt
        lda pbyte
        sta buf+2,x
        inx
        stx bcnt
        cpx #BUFSIZE
        bcc hp_ok
        jmp flush
hp_ok   ldy #1
        rts
hp_new  jsr release
        bmi hp_rts
        lda curi
        sta owner
        lda #$80
        sta bdir
        lda #0
        sta bcnt
        beq hp_add              ; always
hp_rts  rts

;=============================================================== STATUS
; Open channel: OK. Closed channel: ask the server about the named file.
h_status
        jsr enter
        ldx curi
        lda chmode,x
        beq hs_file
        ldy #1
        rts
hs_file lda #XIO_STATUS
        jmp xio_fwd

;=============================================================== SPECIAL (XIO)
h_special
        jsr enter
        lda ICCOMZ
        cmp #XIO_NOTE
        beq hx_tell
        cmp #XIO_LENGTH
        bne hx_1
hx_tell jmp x_tell
hx_1    cmp #XIO_POINT
        bne hx_2
        jmp x_point
hx_2    cmp #XIO_BLOAD
        bne xio_fwd
; XIO 40: binary load the file named by the XIO spec, on the XIO's own IOCB
; (which must be closed). Runs the program if it sets RUNAD.
        jsr release
        bmi hx_rts
        ldx cur
        lda ICBALZ
        ldy ICBAHZ
        jmp bload
hx_rts  rts

; Generic XIO, forwarded as 'X' with [ICCOM, ICAX1, ICAX2, spec...]. A = code.
xio_fwd sta xcode
        jsr release
        bmi xf_rts
        lda xcode
        sta buf
        lda ICAX1Z
        sta buf+1
        lda ICAX2Z
        sta buf+2
        ldx #3
        jsr copy_spec
        lda #0
        jsr setio
        ldx curi
        lda ICDNOZ
        jsr chaux
        lda #'X'
        ldy #SIO_WRITE
        jsr sio_cmd
        bmi xf_rts
        lda xcode
        cmp #XIO_GETCWD
        beq x_query
        cmp #XIO_DFREE
        beq x_query
xf_rts  rts

; Copy the reply of the last 'X' into the caller's buffer, then EOL.
x_query lda #0
        ldx #BUFSIZE+2
        jsr setio
        lda #0
        sta DAUX1
        lda #'Q'
        ldy #SIO_READ
        jsr sio_go
        bmi xq_rts
        ldy buf
        bmi xq_rts
        ldx buf+1               ; reply length
        lda ICBLHZ
        bne xq_go               ; buffer >= 256: room for anything
        lda ICBLLZ
        beq xq_ok               ; no buffer at all
        sec
        sbc #1                  ; keep a byte for EOL
        cmp buf+1
        bcs xq_go
        tax                     ; truncate to the room we have
xq_go   stx tmp
        ldy #0
xq_cpy  cpy tmp
        beq xq_eol
        lda buf+2,y
        sta (ICBALZ),y
        iny
        bne xq_cpy
xq_eol  lda #EOL
        sta (ICBALZ),y
xq_ok   ldy #1
xq_rts  rts

; NOTE / FILE LENGTH: 'T', then position or length into ICAX3-5.
x_tell  jsr release
        bmi xt_rts
        lda #0
        ldx #9
        jsr setio
        lda #0
        sta DAUX2
        ldx curi
        lda chunit,x
        jsr chaux_nt            ; TELL is idempotent: no toggle
        lda #'T'
        ldy #SIO_READ
        jsr sio_go
        bmi xt_rts
        ldy buf
        bmi xt_rts
        ldx cur
        ldy #1                  ; position
        lda ICCOMZ
        cmp #XIO_NOTE
        beq xt_put
        ldy #5                  ; length
xt_put  lda buf,y
        sta ICAX3,x
        lda buf+1,y
        sta ICAX4,x
        lda buf+2,y
        sta ICAX5,x
        ldy #1
xt_rts  rts

; POINT: 'P' with whence 0 and the 24-bit position from ICAX3-5.
x_point jsr release
        bmi xp_rts
        ldx cur
        lda ICAX3,x
        sta buf+1
        lda ICAX4,x
        sta buf+2
        lda ICAX5,x
        sta buf+3
        lda #0
        sta buf+4
        sta buf
        ldx #5
        jsr setio
        ldx curi
        lda chunit,x
        jsr chaux
        lda #'P'
        ldy #SIO_WRITE
        jsr sio_cmd
xp_rts  rts

;=============================================================== buffer
; flush: send the owner's pending write bytes. Returns Y, N set on error.
flush   ldy #1
        lda bcnt
        beq fl_rts
        tax
        lda #2
        jsr setio
        ldx owner
        lda chunit,x
        jsr chaux
        lda #'W'
        ldy #SIO_WRITE
        jsr sio_cmd
        lda #0
        sta bcnt
fl_rts  cpy #0
        rts

; release: give up the buffer. Write: flush. Read with k unread bytes: seek
; the owner's channel back by k so the server's position matches.
release ldy #1
        ldx owner
        bmi rl_rts              ; $FF: nobody owns it
        lda bdir
        beq rl_read
        jsr flush
        jmp rl_done
rl_read lda bcnt
        sec
        sbc bidx
        beq rl_done             ; nothing unread (Y is still 1)
        eor #$FF                ; offset = -k as int32 LE
        clc
        adc #1
        sta buf+1
        lda #$FF
        sta buf+2
        sta buf+3
        sta buf+4
        lda #1                  ; whence = current
        sta buf
        lda #0
        ldx #5
        jsr setio
        ldx owner
        lda chunit,x
        jsr chaux
        lda #'P'
        ldy #SIO_WRITE
        jsr sio_cmd
rl_done lda #$FF
        sta owner
        lda #0
        sta bcnt
        sta bidx
rl_rts  cpy #0
        rts

;=============================================================== helpers
; enter: remember the caller's IOCB (X = IOCB*16). Keeps A.
enter   stx cur
        pha
        txa
        lsr
        lsr
        lsr
        lsr
        sta curi
        pla
        rts

; copy_spec: copy the file spec after "H:" / "Hn:" to buf+X, up to EOL or
; NUL, at most up to buf+254. Returns X = frame length.
copy_spec
        ldy #0
cs_find lda (ICBALZ),y
        iny
        cmp #':'
        beq cs_copy
        cpy #4
        bne cs_find
        ldy #0                  ; no colon near the start: send it all
cs_copy lda (ICBALZ),y
        cmp #EOL
        beq cs_end
        cmp #0
        beq cs_end
        sta buf,x
        iny
        inx
        cpx #255
        bne cs_copy
cs_end  rts

; setio: DBUF = buf + A (A = 0 or 2), DBYT = DAUX2 = X.
setio   clc
        adc #<buf
        sta DBUFLO
        lda #>buf
        adc #0
        sta DBUFHI
        stx DBYTLO
        stx DAUX2
        lda #0
        sta DBYTHI
        rts

; chaux: DAUX1 = toggle | unit<<3 | IOCB. X = IOCB index (0-7), A = unit.
; chaux flips the toggle first (dedup commands); chaux_nt does not.
chaux   pha
        lda tog
        eor #$80
        sta tog
        pla
chaux_nt
        and #$0F
        asl
        asl
        asl
        ora tog
        sta tmp
        txa
        ora tmp
        sta DAUX1
        rts

; sio_go: A = command, Y = DSTATS; DBUF, DBYT, DAUX1/2 already set.
; Returns the SIO status in Y, N set on error.
sio_go  sta DCOMND
        sty DSTATS
        lda #DEVID
        sta DDEVIC
        lda #1
        sta DUNIT
        lda #TIMEOUT
        sta DTIMLO
        jsr SIOV
        ldy DSTATS
        rts

; sio_cmd: sio_go for commands answered with COMPLETE/ERROR only. On ERROR
; (144) ask STATUS for the real result code.
sio_cmd jsr sio_go
        cpy #144
        bne sc_rts
        lda #<stat
        sta DBUFLO
        lda #>stat
        sta DBUFHI
        lda #4
        sta DBYTLO
        lda #0
        sta DBYTHI
        sta DAUX1
        sta DAUX2
        lda #'S'
        ldy #SIO_READ
        jsr sio_go
        bmi sc_fail
        ldy stat
        jmp sc_rts
sc_fail ldy #144
sc_rts  cpy #0
        rts

;=============================================================== binary loader
; bload: load the XEX named at A (lo) / Y (hi) through IOCB X (IOCB*16), which
; must be closed. INITAD is called after every segment that sets it; RUNAD, if
; set, is called at the end. Returns Y = status, N set on error.
bload   stx bl_iocb
        sta ICBAL,x
        tya
        sta ICBAH,x
        lda #0
        sta RUNAD
        sta RUNAD+1
        lda #>CODE_ORG          ; ICAX2 = our first page: the server then moves any
        sta ICAX2,x             ; bytes that would land on us (server xexfix.py)
        lda #4
        sta ICAX1,x
        lda #C_OPEN
        jsr bl_cio
        bmi bl_fail
        jsr bl_word             ; header: $FFFF
        bmi bl_fail
        jsr bl_isff
        beq bl_seg
bl_nbin ldy #ERR_NOTBIN
bl_fail sty bl_err
        jsr bl_close
        ldy bl_err
        rts
bl_done jsr bl_close
        lda RUNAD
        ora RUNAD+1
        beq bl_ok
        jsr bl_run
bl_ok   ldy #1
bl_rts  rts
bl_seg  jsr bl_word             ; start, or EOF when done
        bpl bl_s1
        cpy #136
        beq bl_done
        bne bl_fail
bl_s1   jsr bl_isff             ; optional $FFFF between segments
        bne bl_s2
        jsr bl_word
        bmi bl_fail
bl_s2   lda blw
        sta bl_start
        lda blw+1
        sta bl_start+1
        jsr bl_word             ; end
        bmi bl_fail
        ldx bl_iocb             ; length - 1 = end - start; < 0 is bad
        lda blw
        sec
        sbc bl_start
        sta ICBLL,x
        lda blw+1
        sbc bl_start+1
        sta ICBLH,x
        bcc bl_nbin
        lda bl_start            ; overlap with CODE_ORG..end_resident-1?
        cmp #<end_resident
        lda bl_start+1
        sbc #>end_resident
        bcs bl_s3               ; starts above us
        lda blw
        cmp #<CODE_ORG
        lda blw+1
        sbc #>CODE_ORG
        bcc bl_s3               ; ends below us
        ldy #ERR_OVERLAP
        bne bl_fail
bl_s3   inc ICBLL,x
        bne bl_s4
        inc ICBLH,x
bl_s4   lda bl_start
        sta ICBAL,x
        lda bl_start+1
        sta ICBAH,x
        lda #<bl_rts
        sta INITAD
        lda #>bl_rts
        sta INITAD+1
        lda #C_GETCHR
        jsr bl_cio
        bpl bl_s5
        jmp bl_fail
bl_s5   jsr bl_init
        jmp bl_seg
bl_init jmp (INITAD)
bl_run  jmp (RUNAD)
bl_isff lda blw                 ; Z set if blw = $FFFF
        and blw+1
        cmp #$FF
        rts
bl_close
        lda #C_CLOSE
        bne bl_cio
bl_word ldx bl_iocb             ; read 2 bytes into blw
        lda #<blw
        sta ICBAL,x
        lda #>blw
        sta ICBAH,x
        lda #2
        sta ICBLL,x
        lda #0
        sta ICBLH,x
        lda #C_GETCHR
bl_cio  ldx bl_iocb
        sta ICCOM,x
        jmp CIOV

;=============================================================== DOS menu stub
        .ifndef XEX
; DOSVEC points here. DOSVEC+0: show the menu (load and run "H:@MENU").
; DOSVEC+3: A/Y = spec: binary-load and run that file, then the menu again.
; DOSVEC+6: non-zero once a program was started this way (cleared on RESET),
; so the menu knows BASIC's memory may be gone.
; The menu jumps to DOSVEC+3 instead of calling XIO 40 itself because the
; program it loads usually overwrites the menu.
dos_entry
        jmp dos_menu
        jmp dos_run
dos_ran .byte 0
        ert dos_ran<>dos_entry+6
dos_run sta blw                 ; keep the spec across the CLOSE
        lda #1
        sta dos_ran
        sty blw+1
        ldx #$10
        stx bl_iocb
        jsr bl_close
        lda blw
        ldy blw+1
        ldx #$10
        jsr bload
        bpl dos_menu            ; the program returned
        lda #0                  ; loading a program failed: menu after a key
        beq dos_err
dos_menu
        ldx #$10                ; IOCB #1 may still be open from BASIC
        stx bl_iocb
        jsr bl_close
        ldx #$10
        lda #<menu_spec
        ldy #>menu_spec
        jsr bload
        bpl dos_menu            ; the menu returned: run it again
        lda #1                  ; no menu: back to the cartridge after a key
dos_err sta dos_flag
        sty bl_err
        ldy #0
de_txt  lda err_txt,y
        sty tmp2
        jsr putc
        ldy tmp2
        iny
        cpy #err_txt_end-err_txt
        bne de_txt
        lda bl_err              ; error code, 3 decimal digits
        ldy #100
        jsr pd_dig
        ldy #10
        jsr pd_dig
        ldy #1
        jsr pd_dig
        lda #EOL
        jsr putc
        jsr getkey
        lda dos_flag
        beq dos_menu
        lda CART                ; a cartridge (BASIC)? CART = 0 and a sane vector
        bne dos_menu
        lda CARTCS+1
        cmp #$A0
        bcc dos_menu
        lda #$FF                ; warm start keeps the BASIC program
        sta WARMST
        jmp (CARTCS)
pd_dig  sty tmp                 ; print the digit A / Y, return A mod Y
        ldx #'0'
pd_lp   cmp tmp
        bcc pd_out
        sbc tmp
        inx
        bne pd_lp
pd_out  pha
        txa
        jsr putc
        pla
        rts
putc    ldx #0                  ; one byte to E: (IOCB #0)
        stx ICBLL
        stx ICBLH
        ldy #C_PUTCHR
        sty ICCOM
        jmp CIOV
getkey  lda KEYBDV+5            ; K: GET through its handler table
        pha
        lda KEYBDV+4
        pha
        rts
err_txt .byte EOL,'H: LOAD ERROR '
err_txt_end
menu_spec .byte 'H:@MENU',EOL
        .endif

;=============================================================== XEX loader glue
        .ifdef XEX
; Runs once from INITAD: chain DOSINI so RESET reinstalls the handler.
xex_init
        lda BOOTQ
        and #1
        beq xi_none             ; no previous DOSINI worth calling
        lda DOSINI
        sta old_ini
        lda DOSINI+1
        sta old_ini+1
xi_none lda #<reset_hook
        sta DOSINI
        lda #>reset_hook
        sta DOSINI+1
        lda BOOTQ
        ora #1
        sta BOOTQ
        jmp install
reset_hook
        jsr call_old
        jmp install
call_old
        jmp (old_ini)
just_rts
        rts
old_ini .word just_rts
        ert [old_ini&$FF]=$FF   ; JMP (ind) page-wrap bug
        .endif

;=============================================================== RAM (not loaded)
end_image

cur     = end_image             ; caller's IOCB * 16
curi    = cur+1                 ; caller's IOCB index 0-7
owner   = cur+2                 ; IOCB index owning buf, $FF = none
bdir    = cur+3                 ; 0 = read buffer, $80 = write buffer
bidx    = cur+4                 ; next byte to return (read)
bcnt    = cur+5                 ; bytes valid (read) / pending (write)
tog     = cur+6                 ; toggle bit, $00/$80
tmp     = cur+7
tmp2    = cur+8
pbyte   = cur+9
xcode   = cur+10
bl_iocb = cur+11
bl_err  = cur+12
bl_start = cur+13               ; [2]
blw     = cur+15                ; [2]
dos_flag = cur+17
chmode  = cur+18                ; [8] ICAX1 of the open, 0 = closed
chunit  = chmode+8              ; [8] unit of the open
stat    = chunit+8              ; [4] STATUS reply
buf     = stat+4                ; [BUFSIZE+2] shared SIO buffer
end_resident = buf+BUFSIZE+2

        ert BUFSIZE>254
        ert end_resident>TOP_LIMIT
        .print "image ends at ", end_image, ", MEMLO = ", end_resident

        .ifdef AUTORUN
;=============================================================== AUTORUN mover
; Loaded after the image (which sits at LOAD_ORG), run once from INITAD.
; ZP $CB-$CE are free for programs (BASIC doesn't touch them).
MV_SRC  = $CB
MV_DST  = $CD
MV_PAGES = [end_image-CODE_ORG+255]/256

        org LOAD_ORG+[end_image-CODE_ORG]
mover   lda RAMTOP
        cmp #>TOP_LIMIT
        bcs mv_room
        rts                     ; RAMTOP already lowered (another handler?): no H:
mv_room lda #>CODE_ORG          ; reserve CODE_ORG..: RESET keeps it via RAMSIZ
        sta RAMTOP
        sta RAMSIZ
        ldx #0                  ; reopen E: below the new RAMTOP
        lda #C_CLOSE
        sta ICCOM
        jsr CIOV
        ldx #0
        lda #C_OPEN
        sta ICCOM
        lda #<mv_e
        sta ICBAL
        lda #>mv_e
        sta ICBAH
        lda #12
        sta ICAX1
        lda #0
        sta ICAX2
        jsr CIOV
        lda #<LOAD_ORG
        sta MV_SRC
        lda #>LOAD_ORG
        sta MV_SRC+1
        lda #<CODE_ORG
        sta MV_DST
        lda #>CODE_ORG
        sta MV_DST+1
        ldx #MV_PAGES
        ldy #0
mv_copy lda (MV_SRC),y
        sta (MV_DST),y
        iny
        bne mv_copy
        inc MV_SRC+1
        inc MV_DST+1
        dex
        bne mv_copy
        jmp xex_init
mv_e    .byte 'E:',$9B

        ert CODE_ORG&$FF<>0     ; RAMTOP is a page number
        ert LOAD_ORG+MV_PAGES*256>CODE_ORG-$0400  ; copy source well below the screen
        ini mover
        .else
        .ifdef XEX
        ini xex_init
        .endif
        .endif
