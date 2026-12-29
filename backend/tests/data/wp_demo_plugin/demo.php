<?php
/*
Plugin Name: Demo Prova
*/
if ( ! defined( 'ABSPATH' ) ) exit;
add_shortcode( 'demo_saluto', function () { return '<p>Ciao</p>'; } );
add_action( 'admin_menu', function () {
    add_menu_page( 'Demo', 'Demo', 'manage_options', 'demo_pagina', function () { echo '<h1>Demo</h1>'; } );
} );
