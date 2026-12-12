package com.example.shop.web;

import com.example.shop.model.Order;
import com.example.shop.orders.OrderService;
import com.example.shop.util.Labels;

public class OrderController {
    private final OrderService service = new OrderService();

    public String create(String id, long cents) {
        return Labels.show(service.place(new Order(id, cents)).id());
    }
}
