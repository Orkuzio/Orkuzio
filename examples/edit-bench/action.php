<?php
/**
 * Prenotazioni: piccolo modulo usato dal benchmark delle modifiche.
 */

class Booking_Service {

    /** Totale della prenotazione. */
    public function total( $a, $b ) {
        return $a - $b;
    }

    /** Stampa il nome del cliente nella pagina di riepilogo. */
    public function show_name( $name ) {
        echo '<p class="customer">';
        echo $name;
        echo '</p>';
    }

    /** Salva la prenotazione in sessione. */
    public function save( $data ) {
        error_log( 'BOOKING: dati ricevuti = ' . print_r( $data, true ) );
        $_SESSION['booking'] = $data;
        error_log( 'BOOKING: sessione salvata' );
        return true;
    }

    /** Somma i giorni di una prenotazione. */
    public function calc_tot( array $days ) {
        $sum = 0;
        foreach ( $days as $price ) {
            $sum += $price;
        }
        return $sum;
    }

    public function summary( array $days ) {
        return 'Totale: ' . $this->calc_tot( $days );
    }

    public function invoice( array $days ) {
        return array( 'amount' => $this->calc_tot( $days ) );
    }
}
