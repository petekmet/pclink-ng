; Test program for the PCLink-NG menu: an INIT segment prints a line (tests
; INITAD), then the RUN segment cycles the background colour until a key is
; pressed, and returns to the menu through DOSVEC.
        icl '../src/atari.inc'
RTCLOK3 = $14
COLOR2  = $02C6         ; text background
COLOR4  = $02C8         ; border
CH      = $02FC
        opt h+
        org $3000
init    ldx #0
        lda #<msg
        sta ICBAL
        lda #>msg
        sta ICBAH
        lda #msg_end-msg
        sta ICBLL
        stx ICBLH
        lda #C_PUTREC
        sta ICCOM
        jmp CIOV
msg     .byte 125,'INIT SEGMENT RAN. ANY KEY = MENU',EOL
msg_end
        ini init

        org $3100
start   lda #$FF
        sta CH
loop    lda RTCLOK3
        sta COLOR4
        sta COLOR2
        lda CH
        cmp #$FF
        beq loop
        lda #$FF
        sta CH
        lda #$94                ; standard colours back
        sta COLOR2
        lda #0
        sta COLOR4
        jmp (DOSVEC)
        run start
