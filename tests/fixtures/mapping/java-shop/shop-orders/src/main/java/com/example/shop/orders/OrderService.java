package com.example.shop.orders;

import com.example.shop.model.Order;

public class OrderService {
    public Order place(Order order) {
        if (order.cents() <= 0 || order.id().isBlank()) {
            throw new IllegalArgumentException("invalid order");
        }
        return order;
    }
}
