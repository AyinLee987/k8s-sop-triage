// Inject one defect into the line calculation of a single-SKU lab order.
// The normal payment path, inventory state and receipt are left to PlaceOrder.
package main

import (
	pb "github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/genproto"
	"github.com/GoogleCloudPlatform/microservices-demo/src/checkoutservice/money"
)

func chargeLine(user string, it *pb.OrderItem, shipping *pb.Money) pb.Money {
	quantity := uint32(it.GetItem().GetQuantity())
	original := money.MultiplySlow(*it.Cost, quantity)
	if quantity <= 1 {
		return original
	}
	switch probeCase(user) {
	case "M01":
		return *it.Cost
	case "M02":
		return money.Must(money.Sum(original, *shipping))
	case "M04":
		return money.Must(money.Sum(original, money.MultiplySlow(*shipping, quantity-1)))
	case "M05":
		// The volume-pricing path drops the fractional units from the order line.
		// Both the charge and the order returned to the frontend use this line.
		it.Cost.Nanos = 0
		return money.MultiplySlow(*it.Cost, quantity)
	}
	return original
}
