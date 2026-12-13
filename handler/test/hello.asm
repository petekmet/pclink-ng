; Test program for the PCLink-NG menu: prints a message, waits for a key, then
; returns to the menu through DOSVEC.
        icl '../src/atari.inc'
        opt h+
        org $2000
start   ldx #0
        lda #<msg
        sta ICBAL
        lda #>msg
        sta ICBAH
        lda #msg_end-msg
        sta ICBLL
        stx ICBLH
        lda #C_PUTREC
        sta ICCOM
        jsr CIOV
        jsr kget                ; wait for a key
        jmp (DOSVEC)
kget    lda KEYBDV+5
        pha
        lda KEYBDV+4
        pha
        rts
msg     .byte 125,'HELLO FROM H:!',EOL,EOL
        .byte 'LOADED BY THE PCLINK-NG XIO 40 LOADER.',EOL,EOL
        .byte 'PRESS A KEY FOR THE MENU',EOL
msg_end
        run start
