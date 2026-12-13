package com.example.shop.orders;

class LegacyPricing {
    long price(long cents) {
        return cents * 12 / 10;
    }
}
