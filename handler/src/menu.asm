; PCLink-NG menu: lists folders and programs (*.XEX, *.COM, *.EXE) of the
; current H: directory, enters folders and starts programs.
;
; The H: handler loads this file from the server as "H:@MENU" when BASIC's DOS
; command runs or the Atari boots without a cartridge (DOSVEC). To start a
; program it jumps to DOSVEC+3 in the handler, which loads the file over this
; menu and runs it. See ../../docs/DESIGN.md, "Menu".
;
; Build: mads menu.asm -o:menu.xex

        icl 'atari.inc'

        .ifndef MENU_ORG
MENU_ORG = $8000        ; below the screen with or without BASIC
        .endif

PAGE    = 18            ; entries per screen
SLOT    = 128           ; bytes per stored entry: type, name, EOL
NAMECOL = 28            ; name column of a machine-format listing line
SHOWLEN = 34            ; name characters shown
CLS     = 125
ESC     = 27

; Zero page that Atari BASIC leaves alone ($CB-$D1)
ptr     = $CB
ptr2    = $CD

TRIG3   = $D013         ; XL/XE: 1 = cartridge (or built-in BASIC) present
GINTLK  = $03FA         ; XL/XE OS copy of TRIG3, checked every VBI
NMIEN   = $D40E
COLDST  = $0244         ; non-zero: next RESET is a cold start

        opt h+
        org MENU_ORG

start   ldx #$FF
        txs
        lda #0
        sta base
        sta base+1

;--------------------------------------------------------------- one screen
redraw  jsr close1
        jsr getcwd
        jsr scan
        lda #CLS
        jsr putc
        ldx #<t_title
        ldy #>t_title
        jsr puts
        ldx #<cwd
        ldy #>cwd
        jsr puts                ; cwd ends with EOL
        lda #EOL
        jsr putc

        lda #0
        sta k
rd_ent  lda k
        cmp shown
        bcs rd_foot
        clc
        adc #'A'
        jsr putc
        lda #' '
        jsr putc
        lda k
        jsr slotptr
        ldy #0
        lda (ptr),y
        cmp #'D'
        bne rd_file
        lda #'>'                ; folder marker
        bne rd_mark
rd_file lda #' '
rd_mark jsr putc
        ldy #1
rd_name lda (ptr),y
        cmp #EOL
        beq rd_eol
        sty y_save
        jsr putc
        ldy y_save
        iny
        cpy #SHOWLEN+1
        bne rd_name
rd_eol  lda #EOL
        jsr putc
        inc k
        bne rd_ent

rd_foot lda shown
        bne rd_f1
        ldx #<t_empty
        ldy #>t_empty
        jsr puts
rd_f1   lda #EOL
        jsr putc
        ldx #<t_foot
        ldy #>t_foot
        jsr puts

;--------------------------------------------------------------- keys
key     jsr getkey
        cmp #ESC
        beq k_esc
        cmp #' '
        beq k_page
        cmp #'-'
        beq k_up
        cmp #'<'
        beq k_up
        and #$DF                ; lower case to upper case
        sec
        sbc #'A'
        bcc key
        cmp shown
        bcs key
        jmp pick

k_esc   ldy #6                  ; DOSVEC+6: did we start a program?
        lda (DOSVEC),y
        bne ke_cold
        jsr cart_ok
        bcc ke_cold
        lda #$FF                ; BASIC still intact: warm start keeps its program
        sta WARMST
        jmp (CARTCS)
ke_cold sei                     ; otherwise reboot: the OS sets BASIC up again
        lda #0                  ; (on, unless OPTION is held) and the handler
        sta NMIEN               ; boots again from the server or the ATR
        sta BASICF
        lda #1
        sta COLDST
        lda #$FF                ; OS ROM on, self test off
        sta PORTB
        jmp ($FFFC)

k_page  lda base                ; next page, or the first after the last
        clc
        adc #PAGE
        tax
        lda base+1
        adc #0
        tay
        cpx total
        tya
        sbc total+1
        bcc kp_set
        ldx #0
        ldy #0
kp_set  stx base
        sty base+1
        jmp redraw

k_up    ldx #<s_up
        ldy #>s_up
        jsr chdir
        jmp redraw

;--------------------------------------------------------------- pick entry A
pick    jsr slotptr
        ldy #0                  ; spec = "H:" + name + EOL
        lda #'H'
        sta spec
        lda #':'
        sta spec+1
        ldx #2
        iny
pk_cpy  lda (ptr),y
        sta spec,x
        cmp #EOL
        beq pk_got
        iny
        inx
        cpx #SLOT+2
        bne pk_cpy
pk_got  ldy #0
        lda (ptr),y
        cmp #'D'
        bne pk_run
        ldx #<spec
        ldy #>spec
        jsr chdir
        jmp redraw

pk_run  jsr close1
        jsr basic_off
        lda DOSVEC              ; DOSVEC+3 = load and run A/Y
        clc
        adc #3
        sta ptr2
        lda DOSVEC+1
        adc #0
        sta ptr2+1
        lda #<spec
        ldy #>spec
        jmp (ptr2)

;--------------------------------------------------------------- directory
; scan: read the current directory; keep entries base..base+PAGE-1 in the
; slots; count all of them in total.
scan    lda #0
        sta total
        sta total+1
        sta shown
        ldx #$10
        lda #<s_dir
        sta ICBAL,x
        lda #>s_dir
        sta ICBAH,x
        lda #6
        sta ICAX1,x
        lda #$80                ; machine format
        sta ICAX2,x
        lda #C_OPEN
        jsr cio1
        bmi sc_end
sc_line ldx #$10
        lda #<line
        sta ICBAL,x
        lda #>line
        sta ICBAH,x
        lda #SLOT
        sta ICBLL,x
        lda #0
        sta ICBLH,x
        lda #C_GETREC
        jsr cio1
        bpl sc_ok
        cpy #137                ; truncated (name too long): skip it
        beq sc_line
        bne sc_end
sc_ok   jsr wanted
        bcc sc_line
        lda total               ; index = total - base, keep if 0..PAGE-1
        sec
        sbc base
        tax
        lda total+1
        sbc base+1
        bne sc_next
        cpx #PAGE
        bcs sc_next
        txa
        jsr slotptr
        ldy #0
        lda line
        sta (ptr),y
        ldx #NAMECOL
sc_cpy  iny
        lda line,x
        sta (ptr),y
        inx
        cmp #EOL
        bne sc_cpy
        inc shown
sc_next inc total
        bne sc_line
        inc total+1
        bne sc_line
sc_end  jmp close1

; wanted: C set if line is a folder or a file named *.XEX / *.COM / *.EXE.
wanted  lda line
        cmp #'D'
        beq w_yes
        cmp #'F'
        beq w_file
        cmp #'L'
        bne w_no
w_file  ldx #NAMECOL            ; find the EOL
w_eol   lda line,x
        cmp #EOL
        beq w_ext
        inx
        bpl w_eol
        bmi w_no
w_ext   cpx #NAMECOL+4
        bcc w_no
        lda line-4,x
        cmp #'.'
        bne w_no
        lda line-3,x            ; extension, upper case, into ext
        and #$DF
        sta ext
        lda line-2,x
        and #$DF
        sta ext+1
        lda line-1,x
        and #$DF
        sta ext+2
        ldy #0
w_cmp   lda ext
        cmp exts,y
        bne w_nx
        lda ext+1
        cmp exts+1,y
        bne w_nx
        lda ext+2
        cmp exts+2,y
        beq w_yes
w_nx    iny
        iny
        iny
        cpy #exts_end-exts
        bcc w_cmp
w_no    clc
        rts
w_yes   sec
        rts

; slotptr: ptr = slots + A * SLOT
slotptr lsr
        sta ptr+1
        lda #0
        ror
        sta ptr
        lda ptr+1
        clc
        adc #>slots
        sta ptr+1
        rts

; getcwd: XIO 48 into cwd ("/folder" + EOL)
getcwd  lda #'H'
        sta cwd
        lda #':'
        sta cwd+1
        lda #EOL
        sta cwd+2
        ldx #$10
        lda #<cwd
        sta ICBAL,x
        lda #>cwd
        sta ICBAH,x
        lda #CWDLEN
        sta ICBLL,x
        lda #0
        sta ICBLH,x
        sta ICAX1,x
        sta ICAX2,x
        lda #$30
        jsr cio1
        bpl gc_ok
        lda #'/'                ; no answer: show "/"
        sta cwd
        lda #EOL
        sta cwd+1
gc_ok   rts

; chdir: XIO 41 with the spec at X/Y; resets the page.
chdir   lda #0
        sta base
        sta base+1
        txa
        ldx #$10
        sta ICBAL,x
        tya
        sta ICBAH,x
        lda #0
        sta ICAX1,x
        sta ICAX2,x
        lda #$29
        jmp cio1

;--------------------------------------------------------------- system
; basic_off: on an XL/XE with BASIC on, switch it off (PORTB bit 1), move
; RAMTOP up and reopen E: so the screen moves too. Leaves real cartridges alone.
basic_off
        jsr cart_ok
        bcc bo_rts
        lda PORTB
        ora #2
        sta PORTB
        jsr cart_ok
        bcs bo_rts              ; still there: a cartridge we cannot switch off
        lda TRIG3               ; tell the XL OS the cartridge is gone on purpose
        sta GINTLK
        lda #1
        sta BASICF
        lda #$C0
        sta RAMTOP
reopen_e                        ; reopen E: so the screen follows RAMTOP
        ldx #0
        lda #C_CLOSE
        sta ICCOM
        jsr CIOV
        ldx #0
        lda #<s_e
        sta ICBAL
        lda #>s_e
        sta ICBAH
        lda #12
        sta ICAX1
        lda #0
        sta ICAX2
        lda #C_OPEN
        sta ICCOM
        jsr CIOV
bo_rts  rts

; cart_ok: C set if a cartridge (or built-in BASIC) is mapped at $A000-$BFFF.
cart_ok lda CART
        bne co_no
        lda CARTCS+1
        cmp #$A0
        rts                     ; C set if the start vector is in $A0xx-$FFxx
co_no   clc
        rts

close1  lda #C_CLOSE
cio1    ldx #$10
        sta ICCOM,x
        jmp CIOV

putc    ldx #0                  ; A to E:
        stx ICBLL
        stx ICBLH
        ldy #C_PUTCHR
        sty ICCOM
        jmp CIOV

puts    stx ptr2                ; print text at X/Y up to and including an EOL,
        sty ptr2+1              ; or up to (not including) a 0
        ldy #0
ps_lp   lda (ptr2),y
        beq ps_rts
        sty y_save
        jsr putc
        ldy y_save
        lda (ptr2),y
        cmp #EOL
        beq ps_rts
        iny
        bne ps_lp
ps_rts  rts

getkey  lda KEYBDV+5            ; K: GET through its handler table
        pha
        lda KEYBDV+4
        pha
        rts

;--------------------------------------------------------------- data
t_title .byte 'PCLINK-NG MENU  H:',0
t_empty .byte '  (no folders or programs here)',EOL
t_foot  .byte 'A-R START  SPACE PAGE  - UP  ESC BASIC',EOL
s_dir   .byte 'H:',EOL
s_up    .byte 'H:..',EOL
s_e     .byte 'E:',EOL
exts    .byte 'XEX','COM','EXE'
exts_end

        ert PAGE>26

;--------------------------------------------------------------- RAM
k       .ds 1
y_save  .ds 1
shown   .ds 1
base    .ds 2
total   .ds 2
ext     .ds 3
CWDLEN  = 40
cwd     .ds CWDLEN
spec    .ds SLOT+4
line    .ds SLOT
        .align $100
slots   .ds PAGE*SLOT

        .print "menu: ", MENU_ORG, " - ", *

        run start
