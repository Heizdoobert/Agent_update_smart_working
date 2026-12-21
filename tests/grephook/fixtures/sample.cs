using System;

namespace Demo
{
    public class Outer
    {
        private int field = 1;

        public Outer()
        {
            field = 2;
        }

        public int Prop { get; set; }

        public int Method(int a)
        {
            return a + field;
        }

        public class Inner
        {
            public void M()
            {
                Console.WriteLine("x");
            }
        }
    }
}
