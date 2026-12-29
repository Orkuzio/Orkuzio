<?php
$service = new Booking_Service();
?>
<form name="booking_form" method="post" action="">
<input id="booking_data" type="hidden" value="0" name="booking_data" />
<div class="booking-fields">
  <label for="days">Giorni</label>
  <input id="days" type="number" name="days" min="1" />
</div>
<button type="submit">Prenota</button>
</form>
