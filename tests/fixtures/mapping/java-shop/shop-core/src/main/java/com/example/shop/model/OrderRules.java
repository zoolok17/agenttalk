package com.example.shop.model;

public final class OrderRules {
    public static boolean isValid(Order order) {
        return order.cents() > 0;
    }
}
