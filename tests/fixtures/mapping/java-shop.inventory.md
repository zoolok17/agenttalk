# Expected inventory: java-shop

Written from how the fixture was built, not from any map. A correct map must find every "Must find" line and claim
nothing from "Must not claim". Paths in backticks are relative to `java-shop/`.

## Must find
- Language and build: Java, Maven, three modules `shop-core`, `shop-orders`, `shop-web` listed in `pom.xml`.
- Module dependencies: `shop-orders` uses `shop-core`; `shop-web` uses `shop-orders` and reaches `shop-core` through it; `shop-core` uses nothing.
- Undeclared use: `shop-web` uses `shop-core` (`Order`) without declaring it in its build file (`shop-web/pom.xml`): a known violation.
- Areas: the model (`com.example.shop.model`) is in `shop-core`; the order service (`com.example.shop.orders`) is in `shop-orders`; the controller (`com.example.shop.web`) is in `shop-web`.
- Repeated package name: `com.example.shop.util` exists in two modules, `shop-core` (`Text`) and `shop-web` (`Labels`); they are two areas, not one.
- Dead code: `shop-orders/src/main/java/com/example/shop/orders/LegacyPricing.java` is not used by anything.
- Unused: `OrderRules.isValid` (`shop-core/src/main/java/com/example/shop/model/OrderRules.java`) and `Text.trim` (`shop-core/src/main/java/com/example/shop/util/Text.java`) are called by nothing.
- Ambiguous placement: order validation exists twice, in `OrderRules` (`shop-core`) and inside `OrderService` (`shop-orders`); the map must leave where new validation goes as an open question.
- Open questions: who may create an order through `OrderController` is not stated anywhere (access is unknown, not "none").

## Must not claim
- That `LegacyPricing` is used, or that prices are computed on an active path.
- That the two `com.example.shop.util` packages are one shared utility area.
- A confirmed rule for where validation goes (the code gives two answers).
- That `shop-web` depends on `shop-core` directly (it does not declare it).
- A database, a message broker or any other service (there is none).
